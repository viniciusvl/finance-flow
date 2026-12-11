"""Regressão: `_build_login_deps` importava `LoginDeps` só sob TYPE_CHECKING."""

from types import SimpleNamespace

from app.main import _build_login_deps
from app.web_login import LoginDeps


def test_build_login_deps_runs_without_type_checking_imports():
    partes = SimpleNamespace(
        states=object(), oauth=object(), users=object(), sessions=object(), creator=object()
    )
    deps = _build_login_deps(partes, telegram=object(), base_path="/finance-flow")
    assert isinstance(deps, LoginDeps)
    assert deps.base_path == "/finance-flow"
