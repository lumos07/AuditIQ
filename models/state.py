from typing import Dict, Any, Optional, List
from pydantic import BaseModel, Field, ConfigDict
from datetime import datetime

# === HELPER MODELS ===

class ProcessingMetrics(BaseModel):
    """Processing metrics."""
    tokens_used: int = Field(default=0, description="Tokens used")
    processing_time: float = Field(default=0.0, description="Processing time in seconds")
    cost_estimate: float | None = Field(default=None, description="USD estimate when billing data is available")
    llm_model: str | None = Field(default=None, description="Model reported by Gemini")
    
class QualityMetrics(BaseModel):
    """Quality metrics."""
    confidence_score: float = Field(default=0.0, ge=0.0, le=1.0, description="Confidence score")
    completeness_score: float = Field(default=0.0, ge=0.0, le=1.0, description="Completeness score")

class DocumentInfo(BaseModel):
    """Document information."""
    document_input: Dict[str, Any] = Field(default_factory=dict)
    file_path: str = Field(default="", description="File path")
    filename: str = Field(default="", description="File name")
    file_size: int = Field(default=0, description="File size in bytes")

class TextContent(BaseModel):
    """Extracted text content."""
    raw_text: Optional[str] = Field(default=None, description="Raw extracted text")
    cleaned_text: Optional[str] = Field(default=None, description="Cleaned text")

class ProcessingControl(BaseModel):
    """Processing flow control."""
    processing_stage: str = Field(default="ingestion", description="Current processing stage")
    status: str = Field(default="PROCESSING", description="Processing status")

class LoggingData(BaseModel):
    """Logging and debug data."""
    messages: List[str] = Field(default_factory=list, description="Process messages")
    errors: List[str] = Field(default_factory=list, description="Errors encountered")
    warnings: List[str] = Field(default_factory=list, description="Warnings generated")
    debug_info: Dict[str, Any] = Field(default_factory=dict, description="Debug information")

# === MAIN MODEL ===

class PipelineState(BaseModel):
    """
    Complete processing pipeline state.
    """
    
    model_config = ConfigDict(
        extra='allow',
        validate_assignment=True,
        use_enum_values=True,
        populate_by_name=True
    )
    
    # === MODEL COMPOSITION ===
    document_info: DocumentInfo = Field(default_factory=DocumentInfo)
    text_content: TextContent = Field(default_factory=TextContent)
    processing_control: ProcessingControl = Field(default_factory=ProcessingControl)
    metrics: ProcessingMetrics = Field(default_factory=ProcessingMetrics)
    quality: QualityMetrics = Field(default_factory=QualityMetrics)
    logging: LoggingData = Field(default_factory=LoggingData)
    vendor_rules: str = Field(default="", description="Vendor specific rules")
    is_new_vendor: bool = Field(default=False, description="Indicates if vendor is new")

    extracted_data: Dict[str, Any] = Field(default_factory=dict, description="LLM extracted data")
    # === CONVENIENCE PROPERTIES ===
    
    @property
    def status(self) -> str:
        """Direct access to status."""
        return self.processing_control.status
    
    @property
    def processing_stage(self) -> str:
        """Direct access to processing stage."""
        return self.processing_control.processing_stage
    
    @property
    def confidence_score(self) -> float:
        """Direct access to confidence score."""
        return self.quality.confidence_score
    
    @property
    def completeness_score(self) -> float:
        """Direct access to completeness score."""
        return self.quality.completeness_score
    
    # === STATE METHODS ===
    
    def update_stage(self, stage: str) -> 'PipelineState':
        """Update processing stage."""
        self.processing_control.processing_stage = stage
        return self.add_message(f"Starting stage: {stage}")
    
    def add_message(self, message: str) -> 'PipelineState':
        """Add message to state."""
        timestamp = datetime.now().strftime("%H:%M:%S")
        self.logging.messages.append(f"[{timestamp}] {message}")
        return self
    
    def add_error(self, error: str) -> 'PipelineState':
        """Add error to state."""
        timestamp = datetime.now().strftime("%H:%M:%S")
        self.logging.errors.append(f"[{timestamp}] {error}")
        self.processing_control.status = "FAILED"
        return self
    
    def add_warning(self, warning: str) -> 'PipelineState':
        """Add warning to state."""
        timestamp = datetime.now().strftime("%H:%M:%S")
        self.logging.warnings.append(f"[{timestamp}] {warning}")
        return self
    
    def update_metrics(self, tokens: int = 0, time_delta: float = 0.0) -> 'PipelineState':
        """Update processing metrics."""
        self.metrics.tokens_used += tokens
        self.metrics.processing_time += time_delta
        return self
    
    def update_debug_info(self, updates: dict) -> None:
        """Updates the debug_info dictionary inside self.logging."""
        self.logging.debug_info.update(updates)
