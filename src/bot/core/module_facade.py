"""module_facade — 분할된 모듈들의 하위호환성(from-import 및 mock.patch 관통)을 보장하는 공용 Facade 유틸리티."""

from __future__ import annotations

import sys
import types
from typing import Iterable


def build_owner_map(facade_module_name: str, facade_vars: dict[str, object]) -> dict[str, str]:
    """facade 모듈의 심볼별 원 정의처(owner) 모듈 매핑을 생성한다."""
    owner_map: dict[str, str] = {}
    for name, value in tuple(facade_vars.items()):
        if name.startswith("__") or isinstance(value, types.ModuleType):
            continue
        owner = getattr(value, "__module__", None)
        if owner and owner in sys.modules and owner != facade_module_name:
            owner_map[name] = owner
    return owner_map


def install_facade(
    facade_module_name: str,
    sub_modules: tuple[str, ...],
    extra_targets: Iterable[str] = (),
) -> None:
    """facade 모듈에 setattr/getattr 전파 프록시(_FacadeModule)를 설치한다.

    mock.patch('pkg.facade.X') 호출 시 X 를 보유한 모든 하위 모듈 및 정의처 모듈에
    속성을 동기화하여, 분할 이전의 단일 모듈 패치가 그대로 관통되도록 보장한다.
    """
    facade_mod = sys.modules[facade_module_name]
    owner_by_symbol = build_owner_map(facade_module_name, vars(facade_mod))
    extra_tuple = tuple(extra_targets)

    class _FacadeModule(types.ModuleType):
        def __setattr__(self, name: str, value: object) -> None:
            targets = list(sub_modules)
            owner_mod_name = owner_by_symbol.get(name)
            if owner_mod_name and owner_mod_name not in targets:
                targets.append(owner_mod_name)
            for ext in extra_tuple:
                if ext not in targets:
                    targets.append(ext)
            for mod_name in targets:
                mod = sys.modules.get(mod_name)
                if mod is not None and name in vars(mod):
                    setattr(mod, name, value)
            super().__setattr__(name, value)

        def __getattr__(self, name: str) -> object:
            if name.startswith("__"):
                raise AttributeError(name)
            for mod_name in sub_modules:
                mod = sys.modules.get(mod_name)
                if mod is not None and name in vars(mod):
                    return vars(mod)[name]
            raise AttributeError(f"module {facade_module_name!r} has no attribute {name!r}")

    facade_mod.__class__ = _FacadeModule
