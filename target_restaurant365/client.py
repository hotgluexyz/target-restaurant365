from target_hotglue.client import HotglueSink
from datetime import datetime
import json
import ast
import requests
from singer_sdk.exceptions import FatalAPIError, RetriableAPIError
import backoff
from target_hotglue.common import HGJSONEncoder

class Restaurant365Sink(HotglueSink):

    @property
    def base_url(self) -> str:
        base_url = self.config.get('base_url')
        if not base_url:
            if not self.config.get('store_name'):
                raise ValueError("Set base_url or store_name in the config")
            base_url = f"https://{self.config['store_name']}.restaurant365.com"
        base_url = base_url.rstrip("/")
        base_url = f"{base_url}/APIv1"
        return base_url
    
    @property
    def api_username(self):
        # The R365 API can need a different login than the OData one the tap uses.
        return self.config.get("api_username") or self.config.get("username")

    @property
    def authenticator(self):
        # A cached token is only reused for the login that obtained it.
        access_token = None
        if self.config.get("access_token_username") == self.api_username:
            access_token = self.config.get("access_token")
        if not access_token:
            request_data = {
                "UserName": self.api_username,
                "Password": self._config.get("api_password") or self._config.get("password"),
            }
            token = requests.request("POST", f"{self.base_url}/Authenticate/JWT", params={"format": "json"}, data=request_data)
            access_token = token.json().get("BearerToken") if token.status_code == 200 else None
            if not access_token:
                # A login without R365 API access gets a 200 with no token.
                raise Exception(f"R365 API login returned no bearer token: {token.text}")
            #write in config file
            config_path = f"./config.json"
            with open(config_path) as f:
                config = json.load(f)
            for target in (config, self._config):
                target["access_token"] = access_token
                target["access_token_username"] = self.api_username
            with open(config_path, "w") as outfile:
                json.dump(config, outfile, indent=4)
        return f"{access_token}"

    @property
    def http_headers(self):
        auth_credentials = {
            "Authorization": self.authenticator
        }
        return auth_credentials

    def validate_input(self, record: dict):
        return self.unified_schema(**record).dict()

    def convert_datetime(self, date):
        if isinstance(date, datetime):
            return date.strftime("%Y-%m-%d")
        else:
            return date.split("T")[0]
    
    def parse_json(self, input):
        if isinstance(input, str):
            try:
                return ast.literal_eval(input)
            except:
                return json.loads(input)
        return input
    
    def validate_response(self, response: requests.Response) -> None:
        if response.status_code == 200:
            res_json = response.json()
            if res_json.get("errors", []) or res_json.get("failures", []):
                msg = {"errors": res_json.get("errors"), "failures": res_json.get("failures")}
                raise FatalAPIError(msg)
        if response.status_code in [429] or 500 <= response.status_code < 600:
            msg = self.response_error_message(response)
            raise RetriableAPIError(msg, response)
        elif 400 <= response.status_code < 500:
            try:
                msg = response.text
            except:
                msg = self.response_error_message(response)
            raise FatalAPIError(msg)

    @backoff.on_exception(
        backoff.expo,
        (RetriableAPIError, requests.exceptions.Timeout),
        max_tries=5,
        factor=2,
    )
    def _request(
        self, http_method, endpoint, params={}, request_data=None, headers={}
    ) -> requests.PreparedRequest:
        """Prepare a request object."""
        url = self.url(endpoint)
        headers.update(self.default_headers)
        headers.update({"Content-Type": "application/json"})
        params.update(self.params)
        data = (
            json.dumps(request_data, cls=HGJSONEncoder)
            if request_data
            else None
        )

        response = requests.request(
            method=http_method,
            url=url,
            params=params,
            headers=headers,
            data=data,
            timeout=60
        )
        self.validate_response(response)
        return response
