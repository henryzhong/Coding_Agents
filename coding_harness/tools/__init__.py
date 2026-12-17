from .registry import ToolSpec, ToolRuntime

__all__ = ["ToolSpec", "ToolRuntime", "build_default_runtime"]


def build_default_runtime(settings, workdir, state_manager=None):
    from .shell import bash_spec
    from .files import read_file_spec, write_file_spec, list_dir_spec
    from .git import git_specs
    from .ansible import ansible_specs, vault_specs

    rt = ToolRuntime(settings, workdir, state_manager)
    for spec in [bash_spec(), read_file_spec(), write_file_spec(),
                 list_dir_spec(), *git_specs(), *ansible_specs(), *vault_specs()]:
        rt.register(spec)
    return rt