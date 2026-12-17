import os
import re
import json
import time
import uuid
import shutil
import threading
from pathlib import Path
from typing import Dict, List, Optional, Any, Union


class MemorySystem:
    """
    通用 Agent 四层记忆系统
    层级：Raw Transcripts -> Memory Notes -> Wiki -> Injected Context
    核心原则：原始记录不可变，派生记忆可推翻；记忆是负债而非资产。
    """

    def __init__(self, root_dir: Union[str, Path]):
        self.root = Path(root_dir)
        self.transcripts_dir = self.root / "transcripts"
        self.notes_dir = self.root / "notes"
        self.wiki_dir = self.root / "wiki"
        self.memory_file = self.root / "MEMORY.md"
        self.locks_dir = self.root / ".locks"
        # 复查 fix (R5): 被降级的条目要跨 dream 重建保持，单靠 MEMORY.md 文本标记
        # 会在 _rebuild_injected_index 时被覆盖掉。用登记表做持久化。
        self.archived_file = self.root / "archived.json"
        
        # 初始化目录结构
        for d in [self.transcripts_dir, self.notes_dir, self.wiki_dir, self.locks_dir]:
            d.mkdir(parents=True, exist_ok=True)
            
        self._global_lock = threading.Lock()

    @staticmethod
    def _safe_id(raw: str) -> str:
        """清洗 id，防止路径穿越（../ 或绝对路径写到 store 之外）。

        Code review fix (F5/F6): session_id / note_id 原本直接拼进文件名，
        含 '/' 或 '..' 的 id 可写到任意目录。此处统一限制为 [A-Za-z0-9_.-]
        且拒绝 '.' / '..'，保证文件落在 store 内。
        """
        s = str(raw)
        # 只保留安全字符，路径分隔符和空白全部替换为下划线
        s = re.sub(r'[^A-Za-z0-9_.-]', '_', s)
        # 拒绝纯点号（., .., ...）和以点开头（隐藏文件/相对路径）
        if not s or set(s) == {"."} or s.startswith("."):
            s = "id_" + (s.strip(". ") or "unnamed")
        return s[:180]  # 防止文件名过长

    # 同步盘（iCloud/坚果云/Dropbox）冲突副本：'xxx 2.md' / 'xxx (conflicted copy).md'
    _CONFLICT_RE = re.compile(r"( \d+| \(conflicted copy[^)]*\))\.(md|jsonl)$")

    # ---------------------------------------------------------------- 噪声过滤
    # 2026-11-23（MEMORY_ARCH_REVIEW #5）：基础设施故障不是任务教训。429/LLM
    # 不可达/docker 代理之类的现场记录进 L1 底账可以，但不该派生成 L2 笔记、
    # 不该进陷阱索引与注入层——它们对解题零帮助，还会污染检索结果。
    INFRA_NOISE_RE = re.compile(
        r"429 Too Many|LLM unreachable|transport errors|proxyconnect|"
        r"EnvironmentStartTimeout|invalid signature|error setting certificate|"
        r"address pools have been fully subnetted|daemon connection|"
        r"api/coding/v3/chat/completions|Connection error|SSLError",
        re.I)

    # 2026-11-23（MEMORY_ARCH_REVIEW #4）：planner 委派目标是对任何任务都成立的
    # 通用语句，聚合出的"失败 N 次"对具体任务没有信息量，不该进注入层。
    GENERIC_GOAL_RE = re.compile(
        r"Complete the original task|whole-goal delegation|完成原始任务", re.I)

    def _is_conflict_copy(self, name: str) -> bool:
        return bool(self._CONFLICT_RE.search(name))

    def _list_files(self, directory: Path, suffix: str) -> List[Path]:
        """列出目录下的记忆文件，跳过冲突副本。

        复查 fix (R2): store 放在同步目录时，被删掉的旧文件会被同步盘以
        ' 2' 后缀重新放回来，同一段经历就记了两遍（实测 366 run 变成 505
        条底账、11 条笔记变成 22 条），检索重复、证据计数虚高。
        """
        paths = []
        try:
            for p in directory.glob(f"*{suffix}"):
                if self._is_conflict_copy(p.name):
                    continue
                paths.append(p)
        except OSError:
            return []
        return paths

    def prune_conflict_copies(self) -> List[str]:
        """物理删除冲突副本，返回被删文件名（仅供离线维护脚本调用）。"""
        removed = []
        for d in (self.transcripts_dir, self.notes_dir, self.wiki_dir):
            for p in d.glob("*"):
                if p.is_file() and self._is_conflict_copy(p.name):
                    try:
                        p.unlink()
                        removed.append(f"{d.name}/{p.name}")
                    except OSError:
                        continue
        return removed

    def _note_path(self, note_id: str) -> Path:
        """按清洗后的 id 定位笔记文件。

        复查 fix (R4): write_note 用 _safe_id 落盘，但 promote/demote 仍用原始 id
        找文件，导致含特殊字符的 id 写得进去却提升不了。定位统一走这里。
        """
        return self.notes_dir / f"{self._safe_id(note_id)}.md"

    def _load_archived(self) -> Dict[str, str]:
        """读取已降级条目登记表（id -> 原因）。"""
        if not self.archived_file.exists():
            return {}
        try:
            data = json.loads(self.archived_file.read_text(encoding="utf-8"))
            return data if isinstance(data, dict) else {}
        except (json.JSONDecodeError, ValueError, OSError):
            return {}

    def _save_archived(self, data: Dict[str, str]) -> None:
        with self._file_lock("archived"):
            self.archived_file.write_text(
                json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")

    def _get_lock_path(self, name: str) -> Path:
        """按实体获取锁文件路径，实现并发写隔离"""
        safe_name = re.sub(r'[^\w\-_]', '_', name)
        return self.locks_dir / f"{safe_name}.lock"

    def _file_lock(self, name: str):
        """上下文管理器：基于文件的锁"""
        class FileLock:
            def __init__(self, path: Path):
                self.path = path
                self.fd = None
            
            def __enter__(self):
                self.fd = open(self.path, 'w')
                if os.name == 'nt':
                    import msvcrt
                    msvcrt.locking(self.fd.fileno(), msvcrt.LK_LOCK, 1)
                else:
                    import fcntl
                    fcntl.flock(self.fd.fileno(), fcntl.LOCK_EX)
                return self
            
            def __exit__(self, *args):
                if self.fd:
                    if os.name == 'nt':
                        import msvcrt
                        self.fd.seek(0)
                        msvcrt.locking(self.fd.fileno(), msvcrt.LK_UNLCK, 1)
                    else:
                        import fcntl
                        fcntl.flock(self.fd.fileno(), fcntl.LOCK_UN)
                    self.fd.close()
        
        return FileLock(self._get_lock_path(name))

    def append_transcript(self, session_id: str, role: str, content: str, 
                          metadata: Optional[Dict] = None) -> str:
        """
        L1: 追加原始流水（不可变真相底账）
        只追加，不修改。内容寻址，支持溯源。
        """
        event_id = str(uuid.uuid4())
        timestamp = time.time()
        # 复查 fix (R10): content=None 时 _compute_hash 会抛 AttributeError，
        # 记忆写入失败不该拖垮调用方；统一转成字符串。
        content = "" if content is None else str(content)
        event = {
            "id": event_id,
            "session_id": session_id,
            "timestamp": timestamp,
            "role": role,
            "content": content,
            "metadata": metadata or {},
            "hash": self._compute_hash(content)
        }
        
        # 按会话分文件，避免单文件过大和并发冲突
        # Code review fix: 清洗 session_id 防路径穿越；event 内保留原始 session_id
        safe_session = self._safe_id(session_id)
        transcript_file = self.transcripts_dir / f"{safe_session}.jsonl"

        with self._file_lock(f"transcript_{safe_session}"):
            with open(transcript_file, 'a', encoding='utf-8') as f:
                f.write(json.dumps(event, ensure_ascii=False) + '\n')
        
        return event_id

    def _compute_hash(self, content: str) -> str:
        """简单内容哈希（实际可用 hashlib.sha256）"""
        import hashlib
        return hashlib.sha256(content.encode('utf-8')).hexdigest()[:16]

    def write_note(self, note_id: str, content: str, rule: str, 
                   evidence: str, source_transcript_ids: List[str],
                   validation_status: str = "hypothesis", 
                   warning: str = "", tags: Optional[List[str]] = None) -> Path:
        """
        L2: 写入轻量笔记（Memory Notes）
        结构：规则 + 依据 + 来源transcript id + 验证状态 + 警告
        验证状态：observation/hypothesis/rule/plan/preference/warning
        """
        note_data = {
            "id": note_id,
            "timestamp": time.time(),
            "content": content,
            "rule": rule,
            "evidence": evidence,
            "source_transcript_ids": source_transcript_ids,
            "validation_status": validation_status,
            "warning": warning,
            "tags": tags or [],
            "status": "active"  # active/superseded/retracted/archived
        }
        
        # Code review fix: 清洗 note_id 防路径穿越；笔记 id 字段保留原始值
        safe_note = self._safe_id(note_id)
        note_file = self.notes_dir / f"{safe_note}.md"
        # 复查 fix (R11): id 原样写进 frontmatter，含换行可注入任意元数据字段
        # （例如凭空造出 priority: high 或提前闭合 frontmatter）。写入时压平换行。
        raw_id = str(note_id).replace("\r", " ").replace("\n", " ")

        with self._file_lock(f"note_{safe_note}"):
            with open(note_file, 'w', encoding='utf-8') as f:
                # 前置元数据（YAML-like）
                f.write("---\n")
                f.write(f"id: {raw_id}\n")
                # 复查 fix (R15): 原来 frontmatter 不写 rule，导致
                # _parse_note_metadata 永远取不到规则文本，检索结果只能回退到
                # preview（开头是 YAML 头），agent 看到的是噪声而不是规则。
                f.write(f"rule: {str(rule).replace(chr(10), ' ').replace(chr(13), ' ')}\n")
                f.write(f"timestamp: {note_data['timestamp']}\n")
                f.write(f"validation_status: {validation_status}\n")
                f.write(f"status: active\n")
                f.write(f"tags: {json.dumps(tags or [], ensure_ascii=False)}\n")
                f.write(f"source_transcript_ids: {json.dumps(source_transcript_ids, ensure_ascii=False)}\n")
                f.write("---\n\n")
                f.write(f"# {rule}\n\n")
                f.write(f"## 内容\n{content}\n\n")
                f.write(f"## 依据\n{evidence}\n\n")
                if warning:
                    f.write(f"## 警告\n{warning}\n\n")
                f.write(f"## 来源\n")
                for tid in source_transcript_ids:
                    f.write(f"- transcript:{tid}\n")
        
        return note_file

    def get_injected_context(self, max_lines: int = 200, max_bytes: int = 25 * 1024) -> str:
        """
        L4: 获取注入上下文（极简索引）
        只读取 MEMORY.md 前200行且不超过25KB，在完整条目边界截断
        """
        if not self.memory_file.exists():
            return "# Memory Index\n\n暂无记忆索引。\n"
        
        with open(self.memory_file, 'r', encoding='utf-8') as f:
            content = f.read()
        
        lines = content.split('\n')
        result_lines = []
        current_bytes = 0
        
        truncated = False
        for i, line in enumerate(lines):
            if i >= max_lines:
                truncated = True
                break

            line_bytes = len(line.encode('utf-8')) + 1  # +1 for newline
            if current_bytes + line_bytes > max_bytes:
                # Code review fix (F10): 单行本身超长时，按字节安全截断该行，
                # 而不是整行加入导致突破 max_bytes。中文按字符切避免切断 UTF-8。
                remaining = max_bytes - current_bytes - 1
                if remaining > 0 and line:
                    cut = line
                    while cut and len(cut.encode('utf-8')) + 1 > remaining:
                        cut = cut[:-1]
                    if cut:
                        result_lines.append(cut)
                truncated = True
                break

            result_lines.append(line)
            current_bytes += line_bytes

        # 确保在完整条目边界截断（简单实现：截断到最后一个完整段落）
        result = '\n'.join(result_lines)
        if truncated:
            # 找到最后一个完整的 markdown 段落（有的话优先在段落边界收尾）
            last_complete = result.rfind('\n\n')
            if last_complete > 0:
                result = result[:last_complete]
            # Code review fix: 截断提示也占字节，保证最终 <= max_bytes
            notice = "\n\n... (索引已截断，完整内容请搜索底账)"
            # 复查 fix (R8): 预算小于提示本身时（max_bytes<53），旧逻辑会
            # 直接返回超预算的提示。先回退正文，再按字节回退提示，保证恒不超限。
            # 回退策略：接近末尾的换行才算"段落边界"，否则逐字符回退——
            # 否则单条超长记录会被一路砍到只剩标题，白白浪费预算。
            while result and len((result + notice).encode('utf-8')) > max_bytes:
                lc = result.rfind('\n')
                if lc > 0 and lc > len(result) // 2:
                    result = result[:lc]
                else:
                    result = result[:-1]
            while notice and len((result + notice).encode('utf-8')) > max_bytes:
                notice = notice[:-1]
            result += notice

        return result

    def search(self, query: str, layer: str = "all") -> List[Dict[str, Any]]:
        """
        全文检索：底账 + 笔记 + Wiki
        layer: transcripts/notes/wiki/all
        """
        results = []
        # 复查 fix (R9/R10): query 为空串时 "" in content 恒真，等于把整个库
        # 倒出来；None 则直接 AttributeError。调用方把 query 拼错时不该炸。
        if not isinstance(query, str) or not query.strip():
            return []
        query_lower = query.lower()
        
        # 搜索 transcripts
        if layer in ["all", "transcripts"]:
            for tf in self._list_files(self.transcripts_dir, ".jsonl"):
                with open(tf, 'r', encoding='utf-8') as f:
                    for line in f:
                        # Code review fix (F9): 兼容非 dict JSON 行（如 '"just a string"'）
                        # 及缺失字段，避免 .get/.lower 抛 AttributeError/KeyError
                        try:
                            event = json.loads(line)
                        except (json.JSONDecodeError, ValueError):
                            continue
                        if not isinstance(event, dict):
                            continue
                        content_val = event.get("content")
                        if not isinstance(content_val, str):
                            continue
                        if query_lower in content_val.lower():
                            results.append({
                                "layer": "transcript",
                                "id": event.get("id", ""),
                                "session_id": event.get("session_id", ""),
                                "content": content_val[:200] + "...",
                                "timestamp": event.get("timestamp", 0),
                                "type": "raw_evidence"
                            })
        
        # 搜索 notes
        if layer in ["all", "notes"]:
            for nf in self._list_files(self.notes_dir, ".md"):
                content = nf.read_text(encoding='utf-8')
                if query_lower in content.lower():
                    # 提取元数据
                    meta = self._parse_note_metadata(content)
                    results.append({
                        "layer": "note",
                        "id": nf.stem,
                        "path": str(nf),
                        "rule": meta.get("rule", ""),
                        "validation_status": meta.get("validation_status", "unknown"),
                        "preview": content[:300] + "..."
                    })
        
        # 搜索 wiki
        if layer in ["all", "wiki"]:
            for wf in self._list_files(self.wiki_dir, ".md"):
                content = wf.read_text(encoding='utf-8')
                if query_lower in content.lower():
                    results.append({
                        "layer": "wiki",
                        "id": wf.stem,
                        "path": str(wf),
                        "preview": content[:300] + "..."
                    })
        
        return results

    # ---------------------------------------------------------------- 分词检索
    _STOP = {"the", "a", "an", "and", "or", "to", "of", "in", "for", "on", "is",
             "are", "was", "with", "as", "at", "by", "from", "it", "this",
             "that", "be", "been"}
    _LAYER_W = {"note": 3.0, "wiki": 2.0, "transcript": 1.0}

    @staticmethod
    def _terms(query: str) -> List[str]:
        """提取检索词：ASCII 词 + 中文词（长中文按 2-gram 展开）。

        复查 fix (R14): 原 search() 是整串子串匹配，"exact verification"
        这种多词查询必须逐字连续出现才命中，实际几乎检索不到东西。
        """
        stop = MemorySystem._STOP
        words = [w.lower() for w in re.findall(r"[A-Za-z][\w-]+", query or "")
                 if w.lower() not in stop and len(w) > 2]
        for chunk in re.findall(r"[\u4e00-\u9fff]{2,}", query or ""):
            if len(chunk) <= 4:
                words.append(chunk)
            else:
                words.extend(chunk[i:i + 2] for i in range(len(chunk) - 1))
        return list(dict.fromkeys(words))

    def search_scored(self, query: str, layer: str = "all", top_k: int = 8,
                      mode: str = "OR") -> List[Dict[str, Any]]:
        """分词 + 打分检索，供 agent 端使用（OR 召回，按命中词数与层级加权排序）。"""
        words = self._terms(query)
        if not words:
            return []
        hits = []

        def score(text: str) -> int:
            low = text.lower()
            return sum(1 for w in words if w in low)

        if layer in ("all", "transcripts"):
            for tf in self._list_files(self.transcripts_dir, ".jsonl"):
                with open(tf, 'r', encoding='utf-8') as f:
                    for line in f:
                        try:
                            ev = json.loads(line)
                        except (json.JSONDecodeError, ValueError):
                            continue
                        if not isinstance(ev, dict):
                            continue
                        txt = ev.get("content")
                        if not isinstance(txt, str):
                            continue
                        m = score(txt)
                        if (mode == "AND" and m == len(words)) or (mode == "OR" and m):
                            hits.append({
                                "layer": "transcript", "id": ev.get("id", ""),
                                "session_id": ev.get("session_id", ""),
                                "score": m * self._LAYER_W["transcript"],
                                "content": txt[:220],
                            })
        if layer in ("all", "notes"):
            for nf in self._list_files(self.notes_dir, ".md"):
                txt = nf.read_text(encoding='utf-8')
                m = score(txt)
                if (mode == "AND" and m == len(words)) or (mode == "OR" and m):
                    meta = self._parse_note_metadata(txt)
                    hits.append({
                        "layer": "note", "id": nf.stem, "path": str(nf),
                        "score": m * self._LAYER_W["note"],
                        "rule": meta.get("rule", ""),
                        "validation_status": meta.get("validation_status", "unknown"),
                        "preview": txt[:300],
                    })
        if layer in ("all", "wiki"):
            for wf in self._list_files(self.wiki_dir, ".md"):
                txt = wf.read_text(encoding='utf-8')
                m = score(txt)
                if (mode == "AND" and m == len(words)) or (mode == "OR" and m):
                    hits.append({
                        "layer": "wiki", "id": wf.stem, "path": str(wf),
                        "score": m * self._LAYER_W["wiki"], "preview": txt[:300],
                    })
        hits.sort(key=lambda r: -r["score"])
        return hits[:max(0, int(top_k))]

    def _parse_note_metadata(self, content: str) -> Dict[str, Any]:
        """解析笔记的元数据"""
        meta = {}
        if content.startswith("---"):
            end = content.find("---", 3)
            if end > 0:
                frontmatter = content[3:end]
                for line in frontmatter.split('\n'):
                    if ':' in line:
                        key, value = line.split(':', 1)
                        meta[key.strip()] = value.strip()
        return meta

    def promote(self, note_id: str, target_layer: str = "wiki", 
                reason: str = "", evidence: Optional[List[str]] = None) -> bool:
        """
        提升记忆到更高层：notes -> wiki -> injected
        必须满足：高置信、有证据、跨任务复用价值
        """
        # 复查 fix (R4): 与 write_note 的落盘规则保持一致，否则含特殊字符的 id
        # 能写进去却永远提升不了
        note_file = self._note_path(note_id)
        if not note_file.exists():
            return False
        
        content = note_file.read_text(encoding='utf-8')
        meta = self._parse_note_metadata(content)
        
        # 验证提升门槛
        if meta.get("validation_status") not in ["rule", "validated"]:
            # 只有验证过的规则才能提升
            return False
        
        if target_layer == "wiki":
            return self._promote_to_wiki(note_id, content, meta, reason, evidence)
        elif target_layer == "injected":
            return self._promote_to_injected(note_id, content, meta, reason)
        
        return False

    def _promote_to_wiki(self, note_id: str, content: str, meta: Dict, 
                         reason: str, evidence: Optional[List[str]]) -> bool:
        """提升到 Wiki 层"""
        # 提取标题
        title_match = re.search(r'^# (.+)$', content, re.MULTILINE)
        title = title_match.group(1) if title_match else note_id
        
        wiki_id = f"entity_{self._safe_id(note_id)}"
        wiki_file = self.wiki_dir / f"{wiki_id}.md"
        
        with self._file_lock(f"wiki_{wiki_id}"):
            with open(wiki_file, 'w', encoding='utf-8') as f:
                f.write(f"# {title}\n\n")
                f.write(f"> 来源笔记: [[{note_id}]]\n")
                f.write(f"> 提升原因: {reason}\n")
                f.write(f"> 验证状态: {meta.get('validation_status', 'unknown')}\n\n")
                f.write("## 核心规则\n")
                # 提取内容部分
                content_match = re.search(r'## 内容\n(.+?)(?=\n## |\Z)', content, re.DOTALL)
                if content_match:
                    f.write(content_match.group(1).strip() + "\n\n")
                f.write("## 证据链\n")
                if evidence:
                    for e in evidence:
                        f.write(f"- {e}\n")
                f.write(f"- 原始笔记: [[{note_id}]]\n")
                f.write("\n## 相关链接\n")
                f.write(f"- [[{note_id}]] (源笔记)\n")
        
        return True

    def _promote_to_injected(self, note_id: str, content: str, meta: Dict, reason: str) -> bool:
        """提升到注入层（需极严格门槛）"""
        # 检查当前注入层大小
        current = self.get_injected_context()
        if len(current.encode('utf-8')) > 20 * 1024:  # 接近25KB上限
            # 必须先降级其他条目
            return False
        
        title_match = re.search(r'^# (.+)$', content, re.MULTILINE)
        title = title_match.group(1) if title_match else note_id
        
        # 构建极简索引条目
        entry = f"\n## {title}\n"
        entry += f"- **规则**: {meta.get('rule', title)}\n"
        entry += f"- **状态**: {meta.get('validation_status', 'unknown')}\n"
        entry += f"- **详情**: [[{note_id}]]\n"
        entry += f"- **提升原因**: {reason}\n"
        
        with self._file_lock("memory_index"):
            with open(self.memory_file, 'a', encoding='utf-8') as f:
                f.write(entry)
        
        return True

    def demote(self, item_id: str, from_layer: str, reason: str = "") -> bool:
        """
        降级/下推记忆：injected -> wiki -> notes -> archived
        记忆是负债，过时细节必须下推或删除
        """
        if from_layer == "injected":
            # 从 MEMORY.md 移除（标记为 archived 而非物理删除）
            if not self.memory_file.exists():
                return False

            # 复查 fix (R5): 原来用全局 str.replace 标记，会把其它条目、正文里
            # 同名的 [[id]] 一起改掉，且重复调用会叠加多层 "(archived: ...)"；
            # 另外 dream 重建索引会把标记整页冲掉。改为：
            #   1) 登记到 archived.json，重建索引时跳过；
            #   2) 只标注本条目的 "详情" 行，且幂等。
            archived = self._load_archived()
            archived[str(item_id)] = reason or ""
            self._save_archived(archived)

            lines = self.memory_file.read_text(encoding='utf-8').split('\n')
            changed = False
            for idx, ln in enumerate(lines):
                s = ln.strip()
                if (s.startswith("- **详情**:") and f"[[{item_id}]]" in s
                        and "(archived:" not in s):
                    lines[idx] = ln + f" (archived: {reason})"
                    changed = True
            if changed:
                with self._file_lock("memory_index"):
                    self.memory_file.write_text('\n'.join(lines), encoding='utf-8')
            return True
        
        elif from_layer == "wiki":
            # Wiki 页面标记为 archived
            wiki_file = self.wiki_dir / f"{self._safe_id(item_id)}.md"
            if wiki_file.exists():
                content = wiki_file.read_text(encoding='utf-8')
                new_content = f"> **ARCHIVED**: {reason}\n\n" + content
                wiki_file.write_text(new_content, encoding='utf-8')
                return True
        
        return False

    def dream(self, goal: Optional[str] = None, scope: Optional[List[str]] = None) -> Dict[str, Any]:
        """
        Dreaming 离线整理引擎
        对照原始 transcript 校验笔记、纠错、提升/下推、修复 wiki、生成索引
        """
        run_id = str(uuid.uuid4())
        operations = []

        # 0. 清理同步盘冲突副本：iCloud/坚果云会把删掉的旧文件以 ' 2' 后缀放回来，
        #    不清理则同一段经历被记两遍（复查 R2）。读路径已过滤，这里顺手物理清掉。
        pruned = self.prune_conflict_copies()
        if pruned:
            operations.append({
                "op": "prune_conflict_copies",
                "count": len(pruned),
                "sample": pruned[:3],
                "reason": "同步盘冲突副本，内容与正式文件重复",
            })

        # 1. 冻结输入快照（简化版：记录当前状态）
        snapshot = {
            "timestamp": time.time(),
            "notes_count": len(self._list_files(self.notes_dir, ".md")),
            "wiki_count": len(self._list_files(self.wiki_dir, ".md")),
            "transcripts_count": len(self._list_files(self.transcripts_dir, ".jsonl"))
        }
        
        # 2. 对照 transcript 校验笔记（纠错）
        corrections = self._validate_notes_against_transcripts(scope)
        operations.extend(corrections)
        
        # 3. 构建/修复 Wiki
        wiki_ops = self.build_or_repair_wiki()
        operations.extend(wiki_ops)
        
        # 4. 目标导向整理（如果提供了 goal）
        if goal:
            goal_ops = self._organize_by_goal(goal)
            operations.extend(goal_ops)
        
        # 5. 生成/更新注入层索引
        self._rebuild_injected_index()
        
        # 6. 记录 dream run
        dream_run = {
            "run_id": run_id,
            "timestamp": time.time(),
            "goal": goal,
            "snapshot": snapshot,
            "operations": operations,
            "status": "completed"
        }
        
        # 保存审计日志
        audit_file = self.root / f"dream_run_{run_id}.json"
        with open(audit_file, 'w', encoding='utf-8') as f:
            json.dump(dream_run, f, ensure_ascii=False, indent=2)
        
        return dream_run

    @staticmethod
    def _set_frontmatter(content: str, key: str, value: str) -> str:
        """只改 frontmatter 里的指定键，不碰正文（复查 R7 的教训：正文里出现
        相同字符串会被全局替换误伤，必须逐行处理）。"""
        lines = content.split('\n')
        in_front = False
        seen_key = False
        for idx, ln in enumerate(lines):
            if ln.strip() == '---':
                if not in_front:
                    in_front = True
                    continue
                break  # frontmatter 结束
            if in_front and ln.startswith(f'{key}:'):
                lines[idx] = f'{key}: {value}'
                seen_key = True
        if in_front and not seen_key:
            # frontmatter 里没有该键时，插到结束符前
            for idx, ln in enumerate(lines):
                if ln.strip() == '---' and idx > 0:
                    lines.insert(idx, f'{key}: {value}')
                    break
        return '\n'.join(lines)

    def _validate_notes_against_transcripts(self, scope: Optional[List[str]] = None) -> List[Dict]:
        """对照原始 transcript 校验笔记（降级 + 升级双向）。

        升级通道（2026-11-22 补）：此前 observation 笔记（运行时失败现场）
        只能降不能升，进注入层的大门（rule + priority high）永远关着。
        现在：observation + ≥1 条有效证据 -> hypothesis；
             hypothesis  + ≥3 条有效证据 -> rule。
        只在离线 dream 里执行，运行时绝不触发。"""
        operations = []
        
        for note_file in self._list_files(self.notes_dir, ".md"):
            if scope and note_file.stem not in scope:
                continue
            
            content = note_file.read_text(encoding='utf-8')
            meta = self._parse_note_metadata(content)
            
            # 检查来源 transcript 是否存在
            source_ids_str = meta.get("source_transcript_ids", "[]")
            try:
                source_ids = json.loads(source_ids_str)
            except:
                source_ids = []
            
            # 验证证据链
            valid_evidence = []
            for tid in source_ids:
                if self._transcript_exists(tid):
                    valid_evidence.append(tid)
            
            # 证据不足则降级；证据充足则沿 observation -> hypothesis -> rule 升级
            status = meta.get("validation_status")
            if len(valid_evidence) == 0 and status == "rule":
                # 无证据的规则降级为假设（复查 fix：只改 frontmatter 行）
                new_content = self._set_frontmatter(content, "validation_status", "hypothesis")
                note_file.write_text(new_content, encoding='utf-8')
                operations.append({
                    "op": "demote",
                    "note_id": note_file.stem,
                    "reason": "证据不足，从rule降级为hypothesis",
                    "from": "rule",
                    "to": "hypothesis"
                })
            elif status == "observation" and len(valid_evidence) >= 1:
                new_content = self._set_frontmatter(content, "validation_status", "hypothesis")
                note_file.write_text(new_content, encoding='utf-8')
                operations.append({
                    "op": "promote",
                    "note_id": note_file.stem,
                    "reason": f"现场观察有 {len(valid_evidence)} 条有效证据，升级为假设",
                    "from": "observation",
                    "to": "hypothesis",
                })
            elif status == "hypothesis" and len(valid_evidence) >= 3:
                new_content = self._set_frontmatter(content, "validation_status", "rule")
                note_file.write_text(new_content, encoding='utf-8')
                operations.append({
                    "op": "promote",
                    "note_id": note_file.stem,
                    "reason": f"假设获得 {len(valid_evidence)} 条有效证据，升级为规则",
                    "from": "hypothesis",
                    "to": "rule",
                })
            elif len(valid_evidence) < len(source_ids):
                # 部分证据丢失，标记警告
                operations.append({
                    "op": "flag",
                    "note_id": note_file.stem,
                    "reason": f"部分证据丢失: {len(source_ids) - len(valid_evidence)}条",
                    "valid_evidence": valid_evidence
                })
        
        return operations

    def _transcript_exists(self, transcript_id: str) -> bool:
        """检查 transcript 事件是否存在"""
        for tf in self._list_files(self.transcripts_dir, ".jsonl"):
            with open(tf, 'r', encoding='utf-8') as f:
                for line in f:
                    try:
                        event = json.loads(line)
                        if event.get("id") == transcript_id:
                            return True
                    except:
                        continue
        return False

    def build_or_repair_wiki(self) -> List[Dict]:
        """构建/修复 Wiki：死链检查、重复页合并、索引重建"""
        operations = []
        
        # 收集所有 wiki 页面和链接
        wiki_pages = {}
        all_links = set()
        
        for wf in self._list_files(self.wiki_dir, ".md"):
            content = wf.read_text(encoding='utf-8')
            wiki_pages[wf.stem] = content
            # 提取 [[link]] 格式的链接
            links = re.findall(r'\[\[([^\]]+)\]\]', content)
            all_links.update(links)
        
        # 检查死链
        existing_pages = set(wiki_pages.keys())
        existing_notes = {nf.stem for nf in self._list_files(self.notes_dir, ".md")}
        all_existing = existing_pages | existing_notes
        
        dead_links = all_links - all_existing
        
        # 修复死链：创建占位页面或重定向
        for dead_link in dead_links:
            if dead_link.startswith("entity_"):
                # 尝试从笔记创建
                note_id = dead_link.replace("entity_", "")
                note_file = self._note_path(note_id)
                if note_file.exists():
                    # 自动提升
                    self.promote(note_id, "wiki", "自动修复死链", [])
                    operations.append({
                        "op": "create_wiki",
                        "page": dead_link,
                        "reason": "修复死链，从笔记自动提升"
                    })
        
        # 重建索引页
        # 复查 fix (R12): 上面修死链时可能新建了 wiki 页，但 wiki_pages 是循环前
        # 收集的，新页会漏出索引，要等下一次 dream 才出现。这里补扫一次。
        for wf in self._list_files(self.wiki_dir, ".md"):
            if wf.stem not in wiki_pages:
                try:
                    wiki_pages[wf.stem] = wf.read_text(encoding='utf-8')
                except OSError:
                    wiki_pages[wf.stem] = ""

        index_content = "# Wiki Index\n\n"
        index_content += f"> 最后更新: {time.strftime('%Y-%m-%d %H:%M:%S')}\n\n"
        
        for page_id in sorted(wiki_pages.keys()):
            content = wiki_pages[page_id]
            title_match = re.search(r'^# (.+)$', content, re.MULTILINE)
            title = title_match.group(1) if title_match else page_id
            index_content += f"- [[{page_id}]]: {title}\n"
        
        index_file = self.wiki_dir / "INDEX.md"
        with self._file_lock("wiki_index"):
            index_file.write_text(index_content, encoding='utf-8')
        
        operations.append({
            "op": "rebuild_index",
            "pages": len(wiki_pages),
            "dead_links_fixed": len(dead_links)
        })
        
        return operations

    def _organize_by_goal(self, goal: str) -> List[Dict]:
        """围绕特定目标组织记忆"""
        operations = []
        
        # 简化实现：根据目标关键词标记相关笔记
        goal_keywords = goal.lower().split()
        
        for note_file in self._list_files(self.notes_dir, ".md"):
            content = note_file.read_text(encoding='utf-8')
            content_lower = content.lower()
            
            # 检查是否相关
            relevance = sum(1 for kw in goal_keywords if kw in content_lower)
            if relevance >= 2:  # 至少匹配2个关键词
                # 标记为高优先级
                # 复查 fix (R7): 原来全局 replace("status: active")，会往正文里
                # 同名文本后面也插一行，且可能插多次。改为只在 frontmatter 内插入。
                if "priority: high" not in content:
                    lines = content.split('\n')
                    in_front = False
                    done = False
                    for idx, ln in enumerate(lines):
                        if ln.strip() == '---':
                            if not in_front:
                                in_front = True
                                continue
                            break  # frontmatter 结束
                        if in_front and ln.startswith("status: active"):
                            lines.insert(idx + 1, "priority: high")
                            done = True
                            break
                    if done:
                        note_file.write_text('\n'.join(lines), encoding='utf-8')
                        operations.append({
                            "op": "prioritize",
                            "note_id": note_file.stem,
                            "goal": goal,
                            "relevance": relevance
                        })
        
        return operations

    def _rebuild_injected_index(self):
        """重建注入层索引（极简）"""
        # 只保留高置信、验证过的规则
        high_confidence_notes = []
        # 复查 fix (R5): 降级过的条目不再进注入层，否则 dream 一重建就复活
        archived = self._load_archived()
        
        for note_file in self._list_files(self.notes_dir, ".md"):
            if note_file.stem in archived:
                continue
            content = note_file.read_text(encoding='utf-8')
            meta = self._parse_note_metadata(content)
            
            if (meta.get("validation_status") == "rule" and 
                meta.get("status") == "active" and
                "priority: high" in content):
                high_confidence_notes.append({
                    "id": note_file.stem,
                    "content": content,
                    "meta": meta
                })
        
        # 构建极简索引
        index_lines = [
            "# Memory Index (Injected Context)",
            f"> 生成时间: {time.strftime('%Y-%m-%d %H:%M:%S')}",
            f"> 高置信规则数: {len(high_confidence_notes)}",
            "",
            "## 核心规则",
            ""
        ]
        
        for note in high_confidence_notes[:10]:  # 最多10条
            title_match = re.search(r'^# (.+)$', note["content"], re.MULTILINE)
            title = title_match.group(1) if title_match else note["id"]
            index_lines.append(f"### {title}")
            index_lines.append(f"- **ID**: {note['id']}")
            index_lines.append(f"- **状态**: {note['meta'].get('validation_status', 'unknown')}")
            index_lines.append(f"- **详情**: [[{note['id']}]]")
            index_lines.append("")
        
        # 任务陷阱速查（2026-11-22 新增）：tag 含 task_trap_index 的笔记，
        # 其正文 "- " 开头的行就是「任务名 -> 历史教训」速查。这是注入层唯一的
        # 任务特定内容来源（真正的信息差），由离线 dream 流程维护。
        # 2026-11-23（MEMORY_ARCH_REVIEW #4）：过滤 planner 通用委派目标行，
        # 它们对任何任务都成立、零信息量。
        trap_lines: List[str] = []
        for note_file in self._list_files(self.notes_dir, ".md"):
            if note_file.stem in archived:
                continue
            content = note_file.read_text(encoding='utf-8')
            if '"task_trap_index"' not in content:
                continue
            meta = self._parse_note_metadata(content)
            if meta.get("validation_status") != "rule":
                continue
            # 正文 = 最后一个 '---' 之后的部分（frontmatter 可能含 4 个以上 '---'？
            # 不会：frontmatter 固定首尾两个。取正文后逐行收集速查项。
            parts = content.split('---')
            body = parts[-1] if len(parts) >= 3 else content
            for ln in body.split('\n'):
                s = ln.strip()
                if s.startswith('- ') and len(s) > 4:
                    if self.GENERIC_GOAL_RE.search(s):
                        continue
                    trap_lines.append(s)
        if trap_lines:
            index_lines.extend([
                "## 任务陷阱速查（任务名 -> 历史教训；只对匹配当前任务的内容采取行动，",
                "细节用 memory_search 工具按任务名检索底账）",
                ""
            ])
            index_lines.extend(trap_lines[:60])
            index_lines.append("")

        # 任务成功路径（2026-11-23 新增，MEMORY_ARCH_REVIEW #1）：tag 含
        # task_sketch 的笔记 = 每题最新一次成功 run 的做法摘要（运行时写入，
        # 同题新成功覆盖旧条目）。这是"第二次 encounter 最该查到的东西"——
        # 此前只记失败，agent 查到"这题失败过"却查不到"怎么做能成"。
        sketch_lines: List[str] = []
        for note_file in self._list_files(self.notes_dir, ".md"):
            if note_file.stem in archived:
                continue
            if not note_file.stem.startswith("sketch_"):
                continue
            content = note_file.read_text(encoding='utf-8')
            meta = self._parse_note_metadata(content)
            rule_txt = str(meta.get("rule") or "")
            if rule_txt:
                sketch_lines.append(f"- {rule_txt[:180]}")
        if sketch_lines:
            index_lines.extend([
                "## 任务成功路径（同题历史成功做法；只对匹配当前任务的条目采取行动，",
                "细节用 memory_search 按任务名检索）",
                ""
            ])
            index_lines.extend(sketch_lines[:40])
            index_lines.append("")

        # 任务手册（2026-11-23 新增，MEMORY_ARCH_REVIEW #2）：离线 dream 用
        # LLM 对每题的成功+失败底账做语义蒸馏，产出可执行教训（具体版本号/
        # 命令/避坑动作），tag 含 task_playbook。注入层只放每题前 2 条摘要。
        playbook_lines: List[str] = []
        for note_file in self._list_files(self.notes_dir, ".md"):
            if note_file.stem in archived:
                continue
            if not note_file.stem.startswith("playbook_"):
                continue
            content = note_file.read_text(encoding='utf-8')
            meta = self._parse_note_metadata(content)
            if meta.get("validation_status") not in ("rule", "hypothesis"):
                continue
            title = note_file.stem[len("playbook_"):]
            parts = content.split('---')
            body = parts[-1] if len(parts) >= 3 else content
            pts = [ln.strip()[2:].strip() for ln in body.split('\n')
                   if ln.strip().startswith('- ') and len(ln.strip()) > 4]
            pts = [p for p in pts if not self.GENERIC_GOAL_RE.search(p)][:2]
            for p in pts:
                playbook_lines.append(f"- [{title}] {p[:170]}")
        if playbook_lines:
            index_lines.extend([
                "## 任务手册（离线蒸馏的成功路径与教训；只对匹配当前任务的条目采取行动，",
                "细节用 memory_search 按任务名检索 playbook）",
                ""
            ])
            index_lines.extend(playbook_lines[:45])
            index_lines.append("")

        # 知识地图（2026-11-22 fix）：此前 v3 构建脚本手工 append 这一段，
        # dream 一重建索引就被吞掉（2224B -> 2117B）。改为在这里自动生成，
        # 只要 wiki 导航页存在就一定出现在注入层。
        if (self.wiki_dir / "experience-map.md").exists():
            index_lines.extend([
                "## 知识地图",
                "- [[experience-map]] — 经验地图导航页（方法论+失败模式，详见 wiki/）",
                ""
            ])

        index_lines.extend([
            "## 导航入口",
            "- 检索底账/笔记/wiki: 使用 memory_search 工具（query 为任务名、报错或工具名）",
            "- Wiki导航: 查看 wiki/INDEX.md",
            ""
        ])
        
        with self._file_lock("memory_index"):
            self.memory_file.write_text('\n'.join(index_lines), encoding='utf-8')

    def self_test(self) -> bool:
        """自检：演示完整流程"""
        print("=== MemorySystem Self Test ===\n")
        
        # 1. 写入原始 transcript
        print("1. 写入原始 transcript...")
        session_id = "test_session_001"
        tid1 = self.append_transcript(
            session_id, "user", 
            "数据库查询时，如果返回空结果，应该检查连接字符串是否正确",
            {"task": "db_debug"}
        )
        tid2 = self.append_transcript(
            session_id, "assistant",
            "已验证：空结果通常是因为连接字符串中的数据库名称错误",
            {"validated": True}
        )
        print(f"   写入2条transcript: {tid1[:8]}..., {tid2[:8]}...")
        
        # 2. 写入笔记（从失败到规则的学习闭环）
        print("\n2. 写入笔记（学习闭环）...")
        note_id = "note_db_connection_rule"
        self.write_note(
            note_id=note_id,
            content="当数据库查询返回空结果时，首先检查连接字符串中的数据库名称，而不是查询语句本身",
            rule="数据库空结果排查规则",
            evidence="在session test_session_001中，通过修改连接字符串解决了空结果问题",
            source_transcript_ids=[tid1, tid2],
            validation_status="rule",
            warning="仅适用于连接成功但返回空的情况，不适用于连接失败",
            tags=["database", "debug", "validated"]
        )
        print(f"   创建笔记: {note_id}")
        
        # 3. 检索测试
        print("\n3. 测试检索...")
        results = self.search("数据库")
        print(f"   搜索'数据库'找到 {len(results)} 条结果")
        assert len(results) >= 2, "检索失败"
        
        # 4. Dreaming 离线整理
        print("\n4. 运行 Dreaming 引擎...")
        dream_result = self.dream(goal="数据库查询优化")
        print(f"   Dream run: {dream_result['run_id'][:8]}...")
        print(f"   操作数: {len(dream_result['operations'])}")
        
        # 5. 提升到 Wiki
        print("\n5. 提升到 Wiki...")
        promoted = self.promote(note_id, "wiki", "高价值数据库调试规则", [tid1, tid2])
        print(f"   提升结果: {promoted}")
        
        # 6. 修复 Wiki
        print("\n6. 修复 Wiki...")
        wiki_ops = self.build_or_repair_wiki()
        print(f"   Wiki操作: {len(wiki_ops)} 个")
        
        # 7. 获取注入上下文
        print("\n7. 获取注入上下文（前200行/25KB）...")
        context = self.get_injected_context()
        print(f"   上下文大小: {len(context.encode('utf-8'))} 字节")
        print(f"   行数: {len(context.split(chr(10)))}")
        assert len(context.encode('utf-8')) <= 25 * 1024, "注入上下文超限"
        
        # 8. 验证溯源
        print("\n8. 验证溯源...")
        note_content = (self.notes_dir / f"{note_id}.md").read_text(encoding='utf-8')
        assert tid1 in note_content and tid2 in note_content, "溯源信息丢失"
        print("   溯源验证通过")
        
        print("\n=== Self Test Passed ===")
        return True


def demo():
    """演示完整工作流程"""
    import tempfile
    
    # 使用临时目录演示
    with tempfile.TemporaryDirectory() as tmpdir:
        ms = MemorySystem(tmpdir)
        ms.self_test()


if __name__ == "__main__":
    demo()
