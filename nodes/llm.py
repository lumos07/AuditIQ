import logging
from time import perf_counter

from models.prompts import generate_extraction_prompts
from models.settings import settings
from models.state import PipelineState
from utils.gemini import generate

logger = logging.getLogger(__name__)


def llm_node(state: PipelineState) -> PipelineState:
    state.update_stage("llm_processing")
    try:
        system, prompt = generate_extraction_prompts(state.text_content.cleaned_text, state.vendor_rules)
        started = perf_counter()
        response = generate(
            prompt, system_instruction=system, json_output=True,
            temperature=settings.llm_temperature, top_p=0.9,
        )
        state.extracted_data = response.json_object()
        state.metrics.llm_model = response.model
        state.update_metrics(tokens=response.tokens, time_delta=perf_counter() - started)
        state.processing_control.status = "COMPLETED"
        logger.info("Extraction successful: %s fields, %s tokens", len(state.extracted_data), response.tokens)
        return state.add_message(f"Extraction completed: {len(state.extracted_data)} fields extracted")
    except Exception as exc:
        logger.error("Error in LLM extraction: %s", exc)
        return state.add_error(f"Error in LLM extraction: {exc}")
