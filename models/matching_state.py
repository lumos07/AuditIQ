from typing import Dict, Any, List
from pydantic import BaseModel, Field, ConfigDict


class MatchingState(BaseModel):
    model_config = ConfigDict(extra="allow")

    # Input document paths
    po_file_path: str = Field(default="")
    po_filename: str = Field(default="")
    invoice_file_path: str = Field(default="")
    invoice_filename: str = Field(default="")
    receipt_file_path: str = Field(default="")
    receipt_filename: str = Field(default="")

    # Extracted raw text
    po_text: str = Field(default="")
    invoice_text: str = Field(default="")
    receipt_text: str = Field(default="")

    # Structured data from LLM
    po_data: Dict[str, Any] = Field(default_factory=dict)
    invoice_data: Dict[str, Any] = Field(default_factory=dict)
    receipt_data: Dict[str, Any] | None = None

    # Final matching output
    matching_result: Dict[str, Any] = Field(default_factory=dict)

    # Pipeline control
    status: str = Field(default="PROCESSING")
    stage: str = Field(default="init")
    errors: List[str] = Field(default_factory=list)
    messages: List[str] = Field(default_factory=list)

    def set_stage(self, stage: str) -> "MatchingState":
        self.stage = stage
        self.messages.append(f"Stage: {stage}")
        return self

    def add_error(self, error: str) -> "MatchingState":
        self.errors.append(error)
        self.status = "FAILED"
        return self

    def add_message(self, msg: str) -> "MatchingState":
        self.messages.append(msg)
        return self

    @property
    def failed(self) -> bool:
        return self.status == "FAILED"
