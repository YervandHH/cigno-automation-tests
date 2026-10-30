import allure
import requests

from utils.cigno_api import QA_PARAMS

DEFAULT_TIMEOUT_S = 30


class ApiClient:
    def __init__(self, base_url: str):
        self.base_url = base_url.rstrip("/")
        self.session = requests.Session()

    def request(self, method: str, path: str, **kwargs) -> requests.Response:
        url = f"{self.base_url}/{path.lstrip('/')}"
        kwargs.setdefault("timeout", DEFAULT_TIMEOUT_S)  # requests has no default: a hung server would hang the run
        kwargs["params"] = {**(kwargs.get("params") or {}), **QA_PARAMS}
        with allure.step(f"{method.upper()} {path}"):
            response = self.session.request(method, url, **kwargs)
            allure.attach(
                f"{method.upper()} {url}\n\n{response.status_code}\n\n{response.text}",
                name="response",
                attachment_type=allure.attachment_type.TEXT,
            )
            return response

    def get(self, path: str, **kwargs) -> requests.Response:
        return self.request("GET", path, **kwargs)

    def post(self, path: str, **kwargs) -> requests.Response:
        return self.request("POST", path, **kwargs)

    def put(self, path: str, **kwargs) -> requests.Response:
        return self.request("PUT", path, **kwargs)

    def patch(self, path: str, **kwargs) -> requests.Response:
        return self.request("PATCH", path, **kwargs)

    def delete(self, path: str, **kwargs) -> requests.Response:
        return self.request("DELETE", path, **kwargs)
