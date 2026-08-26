"""Checkpoint serializer that knows our domain models.

LangGraph's msgpack serde refuses unregistered classes in a future release; registering ours
keeps typed pydantic objects in the checkpoint instead of hand-rolled dicts.
"""

from langgraph.checkpoint.serde.jsonplus import JsonPlusSerializer

from durable_analyst.domain.models import (
    ApprovalDecision,
    ApprovalRequest,
    QueryResult,
    RunStatus,
    ToolCallRecord,
)


def make_serde() -> JsonPlusSerializer:
    """Serializer for every checkpointer this service builds."""
    return JsonPlusSerializer(
        allowed_msgpack_modules=[
            ToolCallRecord,
            ApprovalRequest,
            ApprovalDecision,
            QueryResult,
            RunStatus,
        ]
    )
