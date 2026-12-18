import os
import sys
import httpx
from nimbus.client import chat, client


def main():
    for url in ["http://agent:8000/health", "http://domain:8001/health"]:
        print(url, httpx.get(url).raise_for_status().json())
    for name in ["LLM", "EMBEDDING"]:
        try:
            url = os.environ[name + "_BASE_URL"].rstrip("/") + "/models"
            key = os.getenv(name + "_API_KEY")
            response = httpx.get(url, headers={"Authorization": "Bearer " + key} if key else {})
            print(name, response.status_code)
        except httpx.HTTPError as e:
            print(name, type(e).__name__)
    if "smoke" in sys.argv:
        with client() as c:
            r = chat(
                c, "smoke", "Проверь мой текущий тариф. Могу ли я загрузить файл 1300 МиБ?", show=True
            )
            assert r["state"] == "completed" and r["ttft_ms"] is not None and r["sources"]


if __name__ == "__main__":
    main()
