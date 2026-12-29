"""
The worker Lambda's entry point: runs the jobs on the generation queue -- generation jobs (see generation_worker) and story imports (see import_worker).

Attributes:
    KEY_PARAMETERS: dict[str, str] - For each image provider: the environment variable naming the SSM parameter that holds its API key, and the environment variable its caller reads the key from.
    IMAGE_PROVIDER_PARAMETER_ENV: str - Environment variable naming the SSM parameter that says which image provider draws.
"""
import logging
import os
import boto3

from taleboard.generation import image_provider
from taleboard.jobs import generation_worker, import_worker
from taleboard.jobs.queue import message_kind
from taleboard.schema.generation import JobKind

logging.getLogger("taleboard").setLevel(logging.INFO)  # Lambda only shows WARNING+ by default; this surfaces per-call timings

KEY_PARAMETERS = {
    "FAL_API_KEY_PARAMETER": "FAL_KEY",
    "TOGETHER_API_KEY_PARAMETER": "TOGETHER_API_KEY",
}
IMAGE_PROVIDER_PARAMETER_ENV = "IMAGE_PROVIDER_PARAMETER"

def load_api_keys() -> None:
    """
    Puts each image provider's API key into the environment (where its caller looks for it), reading it from SSM Parameter Store.

    Runs once per Lambda container -- warm invocations find the keys already set. Does nothing locally, where the keys come from .env instead.
    """
    for parameter_env, key_env in KEY_PARAMETERS.items():
        parameter = os.environ.get(parameter_env)
        if parameter and key_env not in os.environ:
            os.environ[key_env] = boto3.client("ssm").get_parameter(Name=parameter, WithDecryption=True)["Parameter"]["Value"]

def load_image_provider() -> None:
    """
    Sets which image provider draws (IMAGE_PROVIDER), reading it from SSM Parameter Store.

    Unlike the keys, it's read on every invocation, so switching provider (aws ssm put-parameter) takes effect from the next job -- without a deploy, or waiting for warm containers to retire. Does nothing locally, where IMAGE_PROVIDER comes from .env (or defaults to fal).
    """
    parameter = os.environ.get(IMAGE_PROVIDER_PARAMETER_ENV)
    if parameter:
        os.environ[image_provider.PROVIDER_ENV] = boto3.client("ssm").get_parameter(Name=parameter)["Parameter"]["Value"]


def handler(event: dict, context) -> None:
    """
    Worker Lambda entry point. The queue should deliver one message per invocation (batch size 1).

    Arguments:
        event: dict - SQS event from the generation queue.
        context: LambdaContext - Lambda context, used for the time remaining.
    """
    load_api_keys()
    load_image_provider()
    for record in event["Records"]:
        if message_kind(record["body"]) == JobKind.IMPORT:
            import_worker.handle_record(record)
        else:
            generation_worker.handle_record(record, context.get_remaining_time_in_millis)