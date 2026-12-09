from PyInstaller.utils.hooks import (
    collect_data_files,
    collect_dynamic_libs,
    collect_submodules,
    copy_metadata,
)


_OPTIONAL_COMPONENTS = ("angr.mcp", "angr.angrdb")


def _include_submodule(name: str) -> bool:
    return not any(name == prefix or name.startswith(prefix + ".") for prefix in _OPTIONAL_COMPONENTS)


hiddenimports = collect_submodules("angr", filter=_include_submodule)
datas = collect_data_files("angr") + copy_metadata("angr")
binaries = collect_dynamic_libs("angr")
