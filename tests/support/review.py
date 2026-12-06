"""Record the calls a static review must leave untouched."""
from contextlib import ExitStack, contextmanager
from unittest.mock import patch


HTTP_SEND = "skill2workflow.connectors._open_http_request"
HTTP_CREDENTIALS = "skill2workflow.connectors._apply_http_credentials"
PROVISION_WORKSPACE = "skill2workflow.quickstart._provision_service_workspace"


@contextmanager
def no_calls(*targets):
    with ExitStack() as stack:
        forbidden = [stack.enter_context(patch(target)) for target in targets]
        yield
        for target in forbidden:
            target.assert_not_called()
