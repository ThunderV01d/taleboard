"""
Unit tests for the worker Lambda's set-up: loading the image providers' keys and the active provider from SSM.

Runs against moto's in-memory SSM, so no AWS calls are made and no credentials are needed.

Attributes:
    REGION: str - AWS Region of the fake SSM.
    PROVIDER_PARAMETER: str - Name of the fake provider parameter.
"""
import os

import boto3
import pytest
from moto import mock_aws

from taleboard.generation import image_provider
from taleboard.jobs import worker

REGION = "eu-west-2"
PROVIDER_PARAMETER = "/taleboard/TaleboardStack-test/image-provider"


def _clear(monkeypatch, *names):
    """
    Clears environment variables the worker sets, so each is restored (removed) after the test -- delenv alone records nothing for a variable that isn't set.
    """
    for name in names:
        monkeypatch.setenv(name, "")
        monkeypatch.delenv(name)


@pytest.fixture
def ssm(monkeypatch):
    """
    A fake SSM holding both providers' keys (as SecureStrings) and the provider setting, with the worker's environment pointed at them -- and the keys and provider cleared, as in a fresh container.

    Returns:
        SSM.Client - The fake SSM client.
    """
    for name in ("AWS_ACCESS_KEY_ID", "AWS_SECRET_ACCESS_KEY", "AWS_SESSION_TOKEN"):
        monkeypatch.setenv(name, "testing")
    monkeypatch.setenv("AWS_DEFAULT_REGION", REGION)
    _clear(monkeypatch, *worker.KEY_PARAMETERS.values(), image_provider.PROVIDER_ENV)
    with mock_aws():
        client = boto3.client("ssm", region_name=REGION)
        for parameter_env, key_env in worker.KEY_PARAMETERS.items():
            name = f"/taleboard/test/{key_env.lower()}"
            client.put_parameter(Name=name, Value=f"secret-{key_env}", Type="SecureString")
            monkeypatch.setenv(parameter_env, name)
        client.put_parameter(Name=PROVIDER_PARAMETER, Value="fal", Type="String")
        monkeypatch.setenv(worker.IMAGE_PROVIDER_PARAMETER_ENV, PROVIDER_PARAMETER)
        yield client


def test_both_keys_are_loaded(ssm):
    """
    Verifies that each provider's key is decrypted into the environment variable its caller reads.
    """
    worker.load_api_keys()

    assert os.environ["FAL_KEY"] == "secret-FAL_KEY"
    assert os.environ["TOGETHER_API_KEY"] == "secret-TOGETHER_API_KEY"


def test_a_key_already_set_is_left_alone(ssm, monkeypatch):
    """
    Verifies that a key already in the environment (a warm container, or .env locally) isn't read again.
    """
    monkeypatch.setenv("FAL_KEY", "from-env")

    worker.load_api_keys()

    assert os.environ["FAL_KEY"] == "from-env"


def test_nothing_is_loaded_without_parameters(monkeypatch):
    """
    Verifies that locally, with no parameter names set, nothing touches SSM (and nothing is changed).
    """
    _clear(monkeypatch, *worker.KEY_PARAMETERS, worker.IMAGE_PROVIDER_PARAMETER_ENV, image_provider.PROVIDER_ENV)
    monkeypatch.setattr(worker.boto3, "client", lambda *a, **k: pytest.fail("SSM was called"))

    worker.load_api_keys()
    worker.load_image_provider()

    assert image_provider.PROVIDER_ENV not in os.environ


def test_the_provider_is_read_on_every_invocation(ssm):
    """
    Verifies that the provider comes from its parameter, and that switching the parameter takes effect on the next load -- even in the same (warm) container.
    """
    worker.load_image_provider()
    assert os.environ[image_provider.PROVIDER_ENV] == "fal"

    ssm.put_parameter(Name=PROVIDER_PARAMETER, Value="together", Type="String", Overwrite=True)
    worker.load_image_provider()
    assert os.environ[image_provider.PROVIDER_ENV] == "together"
