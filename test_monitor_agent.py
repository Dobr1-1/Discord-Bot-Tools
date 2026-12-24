from monitor_agent import BotToolsMonitor


class FakeInteractionType:
    def __init__(self, value):
        self.value = value


class FakeInteraction:
    def __init__(self, value):
        self.type = FakeInteractionType(value)


def test_interaction_counter_counts_only_application_commands(tmp_path):
    class FakeBot:
        pass

    agent = BotToolsMonitor(FakeBot(), secret="test", stats_file=str(tmp_path / "stats.json"))
    agent._count_interaction(FakeInteraction(3))  # button component
    assert agent.calls == 0
    agent._count_interaction(FakeInteraction(2))  # application command
    assert agent.calls == 1
    assert '"commands_called": 1' in (tmp_path / "stats.json").read_text(encoding="utf-8")


def test_prefix_and_application_command_events_are_separate(tmp_path):
    class FakeBot:
        pass

    agent = BotToolsMonitor(FakeBot(), secret="test", stats_file=str(tmp_path / "stats2.json"))
    agent._count_call(object())
    agent._count_interaction(FakeInteraction(2))
    agent._count_interaction(FakeInteraction(3))
    assert agent.calls == 2


def test_health_endpoint_returns_live_metrics_and_requires_secret():
    import asyncio
    import json
    from aiohttp.test_utils import make_mocked_request
    from aiohttp import web

    class FakeTree:
        def walk_commands(self):
            return iter([object()])

    class FakeUser:
        name = "TestBot"
        id = 123456

    class FakeBot:
        user = FakeUser()
        guilds = [object(), object(), object()]
        tree = FakeTree()
        def is_ready(self):
            return True
        def walk_commands(self):
            return iter([object()])

    agent = BotToolsMonitor(FakeBot(), secret="secure-key")
    agent.calls = 12
    request = make_mocked_request("GET", "/health", headers={"Authorization": "Bearer secure-key"})
    response = asyncio.run(agent._health(request))
    payload = json.loads(response.body)
    assert payload["online"] is True
    assert payload["guild_count"] == 3
    assert payload["active_commands"] == 2
    assert payload["commands_called"] == 12

    bad_request = make_mocked_request("GET", "/health", headers={"Authorization": "Bearer wrong"})
    try:
        asyncio.run(agent._health(bad_request))
    except web.HTTPUnauthorized:
        pass
    else:
        raise AssertionError("Health endpoint must reject invalid secrets")


def test_server_port_environment_fallback(monkeypatch, tmp_path):
    class FakeBot:
        pass

    monkeypatch.delenv("BOTTOOLS_PORT", raising=False)
    monkeypatch.delenv("PORT", raising=False)
    monkeypatch.setenv("SERVER_PORT", "24816")
    agent = BotToolsMonitor(FakeBot(), secret="test", stats_file=str(tmp_path / "stats3.json"))
    assert agent.port == 24816
