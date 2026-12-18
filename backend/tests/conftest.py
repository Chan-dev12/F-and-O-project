import os, sys, tempfile
sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))
_db = os.path.join(tempfile.mkdtemp(), "test.db")
os.environ.setdefault("DATABASE_URL", f"sqlite:///{_db}")
os.environ["DATA_MODE"] = "demo"
os.environ["LLM_MODE"] = "offline"
os.environ["OFFLINE_STREAM_DELAY"] = "0"
os.environ["APP_API_KEY"] = "test-key"
os.environ["NEWS_ENABLED"] = "false"  # no web calls from tests
os.environ["MOMENTUM_ENABLED"] = "false"  # tests run the scanner by hand
os.environ["WARMUP_ON_START"] = "false"
os.environ["AUTOWATCH_ENABLED"] = "false"
os.environ["ADMIN_USERNAME"] = "admin"
os.environ["ADMIN_PASSWORD"] = "admin-pass-123"
os.environ["SECRET_KEY"] = "test-secret"
os.environ["AUTOPILOT_ENABLED"] = "false"  # tests drive the autopilot by hand
os.environ["MARKET_WRAP_ENABLED"] = "false"  # tests build wraps by hand
