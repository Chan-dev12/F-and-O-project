from app.agents.llm import GeminiPool
from app.config import Settings


class FakeChunk:
    def __init__(self, t): self.content = t


class FakeModel:
    def __init__(self, behaviour): self.behaviour = behaviour
    def stream(self, _msgs):
        if self.behaviour == "quota":
            raise RuntimeError("429 RESOURCE_EXHAUSTED quota exceeded")
        if self.behaviour == "midstream":
            yield FakeChunk("partial ")
            raise RuntimeError("503 unavailable")
        yield FakeChunk("All good. <json>{}</json>")


def test_fallback_through_keys():
    s = Settings(llm_mode="gemini", gemini_api_keys="AIza-key1,AIza-key2,AIza-key3,AIza-key4", gemini_models="m1")
    pool = GeminiPool(s)
    behaviours = {"AIza-key1": "quota", "AIza-key2": "midstream", "AIza-key3": "ok"}
    pool._model = lambda name, key: FakeModel(behaviours.get(key, "ok"))
    events = []
    text = pool.stream("sys", "user", "judge", events.append)
    assert text.startswith("All good")
    kinds = [e["type"] for e in events]
    assert kinds.count("llm_fallback") == 2 and "token_reset" in kinds and events[-1]["key"].endswith("key3")
    assert [k["state"] for k in pool.status()][0] == "resting"
