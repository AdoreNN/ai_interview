import json
from pathlib import Path
from urllib.parse import urlsplit

from gigachat.exceptions import GigaChatException
from gigachat.settings import Settings as SDKSettings
from httpx import HTTPError

from app.agents.nodes.base import LLMOutputError
from app.agents.schemas.turn import StageTurnRequest
from app.agents.stage_turn import run_stage_turn
from app.core.config import get_llm_settings


def main() -> None:
    settings = get_llm_settings()
    if settings.llm_mode != "gigachat" or not settings.gigachat_verify_ssl:
        raise SystemExit("Set LLM_MODE=gigachat and GIGACHAT_VERIFY_SSL=true for the live smoke")
    if not settings.gigachat_credentials.get_secret_value().strip():
        raise SystemExit("GIGACHAT_CREDENTIALS is required for the live smoke")
    sdk = SDKSettings()
    if any(urlsplit(url).scheme != "https" for url in (sdk.base_url, sdk.auth_url)):
        raise SystemExit("The live smoke requires HTTPS for both GigaChat endpoints")

    fixtures_path = Path(__file__).resolve().parents[1] / "contracts/v2/fixtures.json"
    fixtures = json.loads(fixtures_path.read_text(encoding="utf-8"))
    request = StageTurnRequest.model_validate(next(case["value"] for case in fixtures if case["id"] == "turn-start"))
    try:
        run_stage_turn("tech", request)
    except (GigaChatException, HTTPError, LLMOutputError, ValueError) as exc:
        raise SystemExit(f"GigaChat TLS smoke failed ({type(exc).__name__})") from None
    print("GigaChat TLS smoke passed")


if __name__ == "__main__":
    main()
