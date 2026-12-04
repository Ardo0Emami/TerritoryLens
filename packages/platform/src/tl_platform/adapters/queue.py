import uuid
from typing import Any

from tl_platform.ports import Message


class MemoryQueue:
    def __init__(self) -> None:
        self._ready: list[Message] = []
        self._inflight: dict[str, Message] = {}

    def send(self, body: str) -> None:
        self._ready.append(Message(body, uuid.uuid4().hex))

    def receive(self, max_messages: int = 1) -> list[Message]:
        got, self._ready = self._ready[:max_messages], self._ready[max_messages:]
        self._inflight.update((m.receipt, m) for m in got)
        return got

    def ack(self, receipt: str) -> None:
        self._inflight.pop(receipt, None)

    def extend(self, receipt: str, seconds: int) -> None:
        pass


class SqsQueue:
    def __init__(
        self,
        queue_url: str,
        endpoint_url: str | None = None,
        region: str | None = None,
        client: Any = None,
    ) -> None:
        self._url, self._endpoint, self._region, self._client = (
            queue_url,
            endpoint_url,
            region,
            client,
        )

    def _sqs(self) -> Any:
        if self._client is None:  # lazy: no network at construction
            import boto3

            self._client = boto3.client(
                "sqs", region_name=self._region, endpoint_url=self._endpoint
            )
        return self._client

    def send(self, body: str) -> None:
        self._sqs().send_message(QueueUrl=self._url, MessageBody=body)

    def receive(self, max_messages: int = 1) -> list[Message]:
        r = self._sqs().receive_message(
            QueueUrl=self._url, MaxNumberOfMessages=min(max_messages, 10)
        )
        return [Message(m["Body"], m["ReceiptHandle"]) for m in r.get("Messages", [])]

    def ack(self, receipt: str) -> None:
        self._sqs().delete_message(QueueUrl=self._url, ReceiptHandle=receipt)

    def extend(self, receipt: str, seconds: int) -> None:
        self._sqs().change_message_visibility(
            QueueUrl=self._url, ReceiptHandle=receipt, VisibilityTimeout=seconds
        )
