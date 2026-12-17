"""独立本地执行器，旧组件仅在显式导入时加载。"""

from importlib import import_module

__all__ = ["CombatMember", "LingerTrack", "SwitchPriority", "SwitchSelector"]


def __getattr__(name: str):
    if name in __all__:
        return getattr(import_module("wwguide.combat.core"), name)
    raise AttributeError(name)
