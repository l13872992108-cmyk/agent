from gateway.app import _TOOL_NAMES_BY_SERVER
from mcp_servers import GATEWAY_SERVER_BUILDERS


def test_registry_has_stateless_servers():
    assert set(GATEWAY_SERVER_BUILDERS) == {"online", "amap", "knowledge_qa", "figures"}


def test_registry_excludes_platform_audit_server():
    assert "platform" not in GATEWAY_SERVER_BUILDERS


def test_registry_values_are_zero_arg_callables():
    import inspect

    for name, builder in GATEWAY_SERVER_BUILDERS.items():
        sig = inspect.signature(builder)
        assert len(sig.parameters) == 0, f"{name} builder must take no args"


def test_tool_names_by_server_matches_gateway_server_builders():
    """Catalog map and builder registry must cover the same servers (zero-drift guard)."""
    assert set(_TOOL_NAMES_BY_SERVER) == set(GATEWAY_SERVER_BUILDERS)
