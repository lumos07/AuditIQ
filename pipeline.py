# Pipeline principal de procesamiento
import logging
import traceback
from typing import Dict, Any

from langgraph.graph import StateGraph, END
from langgraph.checkpoint.memory import MemorySaver

from models.state import PipelineState, DocumentInfo
from nodes import ingestion_node, extraction_node, cleaning_node, llm_node
from nodes.vendor_router import vendor_router_node
from nodes.profile_builder import profile_builder_node
from nodes.anomaly_detector import anomaly_detector_node

logger = logging.getLogger("Pipeline")

def next_on_success(state: PipelineState) -> str:
    return "stop" if state.status == "FAILED" else "continue"


class Pipeline:
    
    def __init__(self):
        self.graph = None
        self.app = None
        self.initialize_pipeline()
    
    def initialize_pipeline(self):
        try:
            workflow = StateGraph(PipelineState)
            
            # === AÑADIR NODOS ===
            
            # Fase 1: Ingesta
            workflow.add_node("document_ingestion", ingestion_node)
            workflow.add_node("text_extraction", extraction_node)
            workflow.add_node("text_cleaning", cleaning_node)
            workflow.add_node("vendor_router", vendor_router_node)
            workflow.add_node("llm", llm_node)
            workflow.add_node("anomaly_detector", anomaly_detector_node)
            workflow.add_node("profile_builder", profile_builder_node)

            # Punto de entrada
            workflow.set_entry_point("document_ingestion")

            # Flujo secuencial
            workflow.add_conditional_edges("document_ingestion", next_on_success, {"continue": "text_extraction", "stop": END})
            workflow.add_conditional_edges("text_extraction", next_on_success, {"continue": "text_cleaning", "stop": END})
            workflow.add_edge("text_cleaning", "vendor_router")
            workflow.add_edge("vendor_router", "llm")
            workflow.add_conditional_edges("llm", next_on_success, {"continue": "anomaly_detector", "stop": END})
            workflow.add_edge("anomaly_detector", "profile_builder")
            workflow.add_edge("profile_builder", END)

            # Compilar grafo con memoria
            memory = MemorySaver()
            self.app = workflow.compile(checkpointer=memory)
            
            logger.info("Pipeline initialized correctly")
        
        except Exception as e:
            logger.error(f"Error inicializando pipeline: {e}")
            logger.error(traceback.format_exc())
            raise

    async def process(self, file_path: str, filename: str, job_id: str = None, job_storage: dict = None):
        """
        Procesa un archivo PDF a través del pipeline. Yields updates for real-time tracking.
        """
        try:
            logger.info(f"Starting processing of: {filename}")
            
            initial_state = self.create_initial_state(file_path, filename)
            
            import uuid
            thread_id = str(uuid.uuid4())
            config = {"configurable": {"thread_id": thread_id}}
            
            # Ejecutar el grafo
            async for state_update in self.app.astream(initial_state, config=config):
                # We can update job_storage here directly if provided
                if job_id and job_storage and job_id in job_storage:
                    for node_name, diff in state_update.items():
                        if "logging" in diff:
                            log_obj = diff["logging"]
                            messages = log_obj.messages if hasattr(log_obj, "messages") else log_obj.get("messages", [])
                            job_storage[job_id]["logs"] = messages
            
            # Get final state
            final_state = self.app.get_state(config).values

            # Check if there are errors recorded in the state
            if final_state.get("processing_control") and getattr(final_state["processing_control"], "status", "") == "FAILED" or (isinstance(final_state.get("processing_control"), dict) and final_state["processing_control"].get("status") == "FAILED"):
                error_msg = "Unknown pipeline error"
                if final_state.get("logging"):
                    log_obj = final_state["logging"]
                    errs = log_obj.errors if hasattr(log_obj, "errors") else log_obj.get("errors", [])
                    if errs:
                        error_msg = " | ".join(errs)
                raise Exception(error_msg)

            # Safely extract
            text_content = final_state.get("text_content")
            raw_text = text_content.raw_text if hasattr(text_content, "raw_text") else (text_content.get("raw_text") if isinstance(text_content, dict) else "")
            
            result = {
                "processing_control": final_state.get("processing_control"),
                "extracted_data": final_state.get("extracted_data"),
                "metrics": final_state.get("metrics"),
                "raw_text": raw_text
            }

            logger.info(f"Processing completed successfully with required parameters.")
            return result
            
        except Exception as e:
            logger.error(f"Error en pipeline: {e}")
            logger.error(traceback.format_exc())
            raise

    def create_initial_state(self, file_path: str, filename: str) -> PipelineState:
        """Crear estado inicial simplificado."""
        
        document_info = DocumentInfo(
            file_path=file_path,
            filename=filename
        )
        
        return PipelineState(document_info=document_info)
