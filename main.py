"""
API FastAPI escalable para el procesador de PDFs de facturas.
Endpoints separados para upload asíncrono y consulta de resultados.
"""

import base64
from binascii import Error as Base64Error
import logging
from secrets import compare_digest
import traceback
import uuid
from datetime import datetime
from collections.abc import Iterable
from pathlib import Path
from typing import Dict, Any
from urllib.parse import urlsplit
import os

from fastapi import FastAPI, File, UploadFile, HTTPException, BackgroundTasks, Request
from fastapi.responses import StreamingResponse, HTMLResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from dotenv import load_dotenv

# Cargar variables de entorno
load_dotenv()

# Configurar logging
logging.basicConfig(level=logging.INFO)
logger = logging.getLogger("api")

# Importar pipeline y configuraciones
from pipeline import Pipeline
from matching_pipeline import MatchingPipeline
from models.settings import settings
from models.invoice import InvoiceCorrection, InvoiceSubmission
from utils.invoice_validation import validate_invoice
from utils.billing_ledger import ledger_transaction
from utils.api_utils import validate_pdf, save_temp_file
from utils.excel_utils import generar_excel_factura
from database import DatabaseManager
from nodes.profile_builder import generate_and_save_profile

# Create FastAPI app
app = FastAPI(
    title="AuditIQ",
    description="AI-powered invoice intelligence — extraction, anomaly detection, three-way PO reconciliation, and HITL learning",
    version="2.0.0"
)

@app.middleware("http")
async def restrict_operator_access(request: Request, call_next):
    if request.method in {"GET", "HEAD"} and request.url.path == "/ready":
        return await call_next(request)

    password = settings.access_password.get_secret_value() if settings.access_password else ""
    if password:
        scheme, _, token = request.headers.get("authorization", "").partition(" ")
        credentials = b""
        if scheme.lower() == "basic":
            try:
                credentials = base64.b64decode(token, validate=True)
            except (Base64Error, ValueError):
                pass
        if not compare_digest(credentials, f"auditiq:{password}".encode()):
            return JSONResponse(
                {"detail": "Authentication required"},
                status_code=401,
                headers={"WWW-Authenticate": 'Basic realm="AuditIQ", charset="UTF-8"', "Cache-Control": "no-store"},
            )
    elif settings.require_access_password:
        return JSONResponse({"detail": "Operator access is unavailable"}, status_code=503)

    if request.method not in {"GET", "HEAD", "OPTIONS"}:
        origin = request.headers.get("origin")
        if origin:
            try:
                parsed = urlsplit(origin)
                same_host = parsed.scheme in {"https", "http"} and parsed.netloc.lower() == request.headers.get("host", "").lower()
            except ValueError:
                same_host = False
            trusted_frontend = settings.frontend_origin and origin == settings.frontend_origin.rstrip("/")
            if not (same_host or trusted_frontend):
                return JSONResponse({"detail": "Cross-origin requests are not permitted"}, status_code=403)

    response = await call_next(request)
    if password or settings.frontend_origin:
        response.headers["Cache-Control"] = "no-store"
    return response


@app.get("/ready", include_in_schema=False)
async def readiness() -> dict[str, str]:
    return {"status": "ready"}


# Serve frontend at /app
_frontend_dir = Path(__file__).parent / "frontend"
if _frontend_dir.exists():
    app.mount("/app", StaticFiles(directory=str(_frontend_dir), html=True), name="frontend")

@app.get("/", response_class=HTMLResponse)
async def root_redirect():
    return '<meta http-equiv="refresh" content="0; url=/app/index.html">'

# ================================
# INSTANCIAS GLOBALES
# ================================

job_storage = {}          # {job_id: invoice job data}
match_job_storage = {}    # {job_id: matching job data}
pipeline = Pipeline()
matching_pipeline = MatchingPipeline()
db_manager = None  # Se inicializa en startup

class JobStatus:
    PENDING = "PENDING"
    PROCESSING = "PROCESSING"
    COMPLETED = "COMPLETED"
    FAILED = "FAILED"

# ================================
# EVENTOS DE LIFECYCLE
# ================================

@app.on_event("startup")
async def startup_event():
    """Inicializar conexiones al arrancar la aplicación."""
    global db_manager

    if settings.require_access_password:
        password = settings.access_password.get_secret_value() if settings.access_password else ""
        if not password.strip():
            raise RuntimeError("ACCESS_PASSWORD must be configured for hosted AuditIQ.")
        with ledger_transaction(settings.billing_ledger_path):
            pass

    if not settings.database_url:
        logger.warning("DATABASE_URL not set — running without database. Save/list endpoints will return 503.")
        return

    try:
        db_manager = DatabaseManager(settings.database_url)
        await db_manager.conectar()
        logger.info("Conexión a base de datos establecida")
    except Exception as e:
        logger.error(f"Error conectando a base de datos: {e}")
        logger.warning("La aplicación continuará sin conexión a BD")

@app.on_event("shutdown")
async def shutdown_event():
    """Cerrar conexiones al apagar la aplicación."""
    if db_manager:
        await db_manager.cerrar_conexion()
        logger.info("Conexión a base de datos cerrada")

# ================================
# FUNCIONES AUXILIARES
# ================================

def create_job_id() -> str:
    """Genera un ID único para el trabajo."""
    return str(uuid.uuid4())

async def process_file_background(job_id: str, file_path: str, filename: str):
    """Procesa el archivo en background y actualiza el estado."""
    try:
        logger.info(f"[{job_id}] Iniciando procesamiento de: {filename}")
        
        # Actualizar estado a PROCESSING
        job_storage[job_id].update({
            "status": JobStatus.PROCESSING,
            "started_at": datetime.now().isoformat()
        })

        job_storage[job_id]["logs"] = []
        # Procesar archivo con el pipeline
        result = await pipeline.process(file_path=file_path, filename=filename, job_id=job_id, job_storage=job_storage)
        
        # Update with successful result
        job_storage[job_id].update({
            "status": JobStatus.COMPLETED,
            "completed_at": datetime.now().isoformat(),
            "result": result,
            "filename": filename  # Save filename for later use
        })
        
        logger.info(f"[{job_id}] Processing completed successfully")
        
    except Exception as e:
        logger.error(f"[{job_id}] Error en procesamiento: {str(e)}")
        logger.error(traceback.format_exc())
        
        # Actualizar con error
        job_storage[job_id].update({
            "status": JobStatus.FAILED,
            "completed_at": datetime.now().isoformat(),
            "error": str(e)
        })
    
    finally:
        # Limpiar archivo temporal
        try:
            if os.path.exists(file_path):
                os.unlink(file_path)
                logger.info(f"[{job_id}] Archivo temporal eliminado: {file_path}")
        except Exception as e:
            logger.error(f"[{job_id}] Error eliminando archivo: {e}")

# ================================
# ENDPOINTS - PROCESAMIENTO
# ================================

@app.post("/upload")
async def upload_pdf(
    background_tasks: BackgroundTasks,
    file: UploadFile = File(...)
) -> Dict[str, Any]:
    """
    Endpoint para subir PDF y iniciar procesamiento asíncrono.
    
    Args:
        file: Archivo PDF de la factura
        
    Returns:
        Dict con job_id y estado inicial
    """
    try:
        # Validar archivo PDF
        file_content = validate_pdf(file, settings.max_pdf_size_mb)

        # Crear job ID único
        job_id = create_job_id()
        
        # Guardar archivo temporal
        temp_file_path = save_temp_file(file_content, file.filename, Path(settings.temp_dir))
        logger.info(f"[{job_id}] Archivo guardado: {temp_file_path}")

        # Validar que el archivo existe
        if not temp_file_path.exists():
            raise HTTPException(status_code=400, detail="El archivo no se pudo guardar correctamente.")

        # Crear entrada en job_storage
        job_storage[job_id] = {
            "job_id": job_id,
            "status": JobStatus.PENDING,
            "filename": file.filename,
            "file_size_mb": round(len(file_content) / (1024 * 1024), 2),
            "created_at": datetime.now().isoformat(),
            "file_path": str(temp_file_path)
        }

        # Iniciar procesamiento en background
        background_tasks.add_task(
            process_file_background,
            job_id,
            str(temp_file_path),
            file.filename
        )
        
        logger.info(f"[{job_id}] Job creado para: {file.filename}")

        return {
            "job_id": job_id,
            "status": JobStatus.PENDING,
            "message": "File uploaded successfully. Processing started.",
            "filename": file.filename,
            "estimated_time_seconds": 30
        }

    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Error in upload: {str(e)}")
        logger.error(traceback.format_exc())
        raise HTTPException(status_code=500, detail=f"Internal error: {str(e)}")


@app.get("/status/{job_id}")
async def get_job_status(job_id: str) -> Dict[str, Any]:
    """
    Consulta el estado de un trabajo de procesamiento.
    
    Args:
        job_id: ID del trabajo
        
    Returns:
        Dict con estado actual del trabajo
    """
    if job_id not in job_storage:
        raise HTTPException(status_code=404, detail="Job ID no encontrado")
    
    job_data = job_storage[job_id]
    
    response = {
        "job_id": job_id,
        "status": job_data["status"],
        "filename": job_data["filename"],
        "created_at": job_data["created_at"]
    }
    
    # Agregar campos específicos según el estado
    if "logs" in job_data:
        response["logs"] = job_data["logs"]
        
    if job_data["status"] == JobStatus.PROCESSING and "started_at" in job_data:
        response["started_at"] = job_data["started_at"]
    
    elif job_data["status"] == JobStatus.COMPLETED:
        response.update({
            "completed_at": job_data["completed_at"],
            "result_available": True
        })
    
    elif job_data["status"] == JobStatus.FAILED:
        response.update({
            "completed_at": job_data["completed_at"],
            "error": job_data["error"]
        })
    
    return response


@app.get("/result/{job_id}")
async def get_job_result(job_id: str) -> Dict[str, Any]:
    """
    Obtiene el resultado completo de un trabajo completado.
    
    Args:
        job_id: ID del trabajo
        
    Returns:
        Dict con resultado completo del procesamiento
    """
    if job_id not in job_storage:
        raise HTTPException(status_code=404, detail="Job ID no encontrado")
    
    job_data = job_storage[job_id]
    
    if job_data["status"] != JobStatus.COMPLETED:
        raise HTTPException(
            status_code=400, 
            detail=f"El trabajo está en estado '{job_data['status']}'. Solo trabajos COMPLETED tienen resultados."
        )
    
    result = job_data["result"].copy()
    
    # Agregar metadata del job
    result["job_metadata"] = {
        "job_id": job_id,
        "filename": job_data["filename"],
        "file_size_mb": job_data["file_size_mb"],
        "created_at": job_data["created_at"],
        "completed_at": job_data["completed_at"]
    }
    
    return result

# ================================
# ENDPOINTS - BASE DE DATOS
# ================================

@app.post("/save-invoice")
async def save_invoice(datos: InvoiceSubmission) -> Dict[str, Any]:
    """
    Saves processed invoice to PostgreSQL.
    
    Args:
        datos: Dictionary with invoice data (frontend format)
    
    Returns:
        Dict with confirmation and invoice_id
    
    Raises:
        HTTPException: If saving fails or DB unavailable
    """
    if not db_manager:
        raise HTTPException(
            status_code=503,
            detail="Database not available. Check configuration."
        )
    
    try:
        # Get filename from the last processed job (optional)
        report = validate_invoice(datos)
        invoice_data = datos.model_dump(exclude={'filename'}) | report.snapshot()
        factura_id = await db_manager.guardar_factura(invoice_data, datos.filename)
        
        logger.info(f"Invoice saved successfully with ID: {factura_id}")
        
        return {
            "success": True,
            "factura_id": factura_id,
            **report.snapshot(),
            "message": f"Invoice #{factura_id} saved successfully"
        }
    
    except Exception as e:
        logger.error(f"Error saving invoice: {e}")
        logger.error(traceback.format_exc())
        raise HTTPException(
            status_code=500,
            detail=f"Error saving: {str(e)}"
        )


@app.post("/learn-from-correction")
async def learn_from_correction(
    background_tasks: BackgroundTasks,
    payload: InvoiceCorrection
) -> Dict[str, Any]:
    """
    Recibe la corrección manual del usuario y la envía al Profile Builder
    para aprender las reglas de este vendedor.
    """
    job_id = payload.job_id
    corrected_data = payload.corrected_data

    if job_id not in job_storage:
        raise HTTPException(status_code=404, detail="Job ID no encontrado")

    job_data = job_storage[job_id]
    if job_data.get("status") != JobStatus.COMPLETED:
        raise HTTPException(status_code=400, detail="El job aún no ha terminado")

    raw_text = job_data.get("result", {}).get("raw_text")
    if not raw_text:
        raise HTTPException(status_code=400, detail="No hay raw_text disponible para este job")

    seller_gstin = (corrected_data.seller_gstin or "").strip().upper()
    if not seller_gstin:
        raise HTTPException(status_code=400, detail="No se proporcionó seller_gstin en la corrección")

    report = validate_invoice(corrected_data)
    if report.status != "PASSED":
        raise HTTPException(status_code=422, detail=report.snapshot())

    logger.info(f"[{job_id}] Iniciando aprendizaje HITL para GSTIN: {seller_gstin}")

    # Ejecutar el aprendizaje en background para no bloquear
    background_tasks.add_task(
        generate_and_save_profile,
        detected_gstin=seller_gstin,
        extracted_json=corrected_data.model_dump(mode="json"),
        raw_text=raw_text
    )

    return {
        "success": True,
        "message": f"Aprendizaje iniciado en background para el vendedor {seller_gstin}"
    }


@app.post("/save-invoice-excel")
async def save_invoice_excel(datos: InvoiceSubmission) -> StreamingResponse:
    """
    Generates and downloads an Excel file with the invoice data.
    
    Args:
        datos: Dictionary with invoice data (frontend format)
    
    Returns:
        StreamingResponse: Excel file for download
    
    Raises:
        HTTPException: If there's an error generating the Excel
    """
    try:
        # Get filename
        filename = datos.filename or 'processed_invoice.pdf'
        report = validate_invoice(datos)
        invoice_data = datos.model_dump(exclude={'filename'}) | report.snapshot()
        excel_buffer = generar_excel_factura(invoice_data, filename)
        
        # Generate Excel filename
        timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        excel_filename = f"invoice_{timestamp}.xlsx"
        
        logger.info(f"Excel generated: {excel_filename}")
        
        # Return as download
        return StreamingResponse(
            excel_buffer,
            media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            headers={
                "Content-Disposition": f"attachment; filename={excel_filename}"
            }
        )
    
    except Exception as e:
        logger.error(f"Error generating Excel: {e}")
        logger.error(traceback.format_exc())
        raise HTTPException(
            status_code=500,
            detail=f"Error generating Excel: {str(e)}"
        )


@app.get("/invoices")
async def list_invoices(limite: int = 50, offset: int = 0) -> Dict[str, Any]:
    """
    Lista facturas guardadas con paginación.
    
    Args:
        limite: Cantidad máxima de registros (default: 50)
        offset: Registros a saltar (default: 0)
    
    Returns:
        Lista de facturas
    """
    if not db_manager:
        raise HTTPException(
            status_code=503,
            detail="Base de datos no disponible"
        )
    
    try:
        facturas = await db_manager.listar_facturas(limite, offset)
        
        return {
            "total": len(facturas),
            "facturas": facturas,
            "limite": limite,
            "offset": offset
        }
    
    except Exception as e:
        logger.error(f"Error listando facturas: {e}")
        raise HTTPException(status_code=500, detail=str(e))


@app.get("/facturas/{factura_id}")
async def obtener_factura(factura_id: int) -> Dict[str, Any]:
    """
    Obtiene una factura específica con sus items.
    
    Args:
        factura_id: ID de la factura
    
    Returns:
        Factura completa con items
    """
    if not db_manager:
        raise HTTPException(
            status_code=503,
            detail="Base de datos no disponible"
        )
    
    try:
        factura = await db_manager.obtener_factura(factura_id)
        
        if not factura:
            raise HTTPException(
                status_code=404,
                detail=f"Factura {factura_id} no encontrada"
            )
        
        return factura
    
    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Error obteniendo factura: {e}")
        raise HTTPException(status_code=500, detail=str(e))

# ================================
# ENDPOINTS - UTILIDADES
# ================================

@app.get("/jobs")
async def list_jobs(limit: int = 10) -> Dict[str, Any]:
    """
    Lista los trabajos recientes (útil para debugging).
    
    Args:
        limit: Número máximo de trabajos a retornar
        
    Returns:
        Lista de trabajos con información básica
    """
    jobs = list(job_storage.values())
    
    # Ordenar por fecha de creación (más recientes primero)
    jobs.sort(key=lambda x: x["created_at"], reverse=True)
    
    # Limitar cantidad
    jobs = jobs[:limit]
    
    # Simplificar información para la lista
    simplified_jobs = []
    for job in jobs:
        simplified = {
            "job_id": job["job_id"],
            "status": job["status"],
            "filename": job["filename"],
            "created_at": job["created_at"]
        }
        
        if job["status"] == JobStatus.COMPLETED:
            simplified["completed_at"] = job["completed_at"]
        elif job["status"] == JobStatus.FAILED:
            simplified["error"] = job.get("error", "Unknown error")
            
        simplified_jobs.append(simplified)
    
    return {
        "total_jobs": len(job_storage),
        "jobs": simplified_jobs
    }


@app.delete("/jobs/{job_id}")
async def delete_job(job_id: str) -> Dict[str, Any]:
    """
    Elimina un trabajo del almacenamiento.
    
    Args:
        job_id: ID del trabajo a eliminar
        
    Returns:
        Confirmación de eliminación
    """
    if job_id not in job_storage:
        raise HTTPException(status_code=404, detail="Job ID no encontrado")
    
    job_data = job_storage.pop(job_id)
    
    # Limpiar archivo si aún existe
    if "file_path" in job_data and os.path.exists(job_data["file_path"]):
        try:
            os.unlink(job_data["file_path"])
            logger.info(f"Archivo eliminado: {job_data['file_path']}")
        except Exception as e:
            logger.warning(f"No se pudo eliminar archivo: {e}")
    
    return {
        "message": f"Job {job_id} eliminado exitosamente",
        "deleted_job": {
            "job_id": job_id,
            "filename": job_data["filename"],
            "status": job_data["status"]
        }
    }

# ================================
# ENDPOINTS - PO RECONCILIATION
# ================================

async def run_matching_background(
    job_id: str,
    po_path: str,
    po_filename: str,
    invoice_path: str,
    invoice_filename: str,
    receipt_path: str = "",
    receipt_filename: str = "",
):
    """Run matching pipeline in background and write result to match_job_storage."""
    try:
        match_job_storage[job_id].update({
            "status": JobStatus.PROCESSING,
            "started_at": datetime.now().isoformat(),
        })
        result = await matching_pipeline.process(
            po_file_path=po_path,
            po_filename=po_filename,
            invoice_file_path=invoice_path,
            invoice_filename=invoice_filename,
            receipt_file_path=receipt_path,
            receipt_filename=receipt_filename,
        )
        match_job_storage[job_id].update({
            "status": JobStatus.COMPLETED,
            "completed_at": datetime.now().isoformat(),
            "result": result,
        })
        logger.info(f"[match:{job_id}] Matching completed")
    except Exception as exc:
        logger.error(f"[match:{job_id}] Matching failed: {exc}")
        match_job_storage[job_id].update({
            "status": JobStatus.FAILED,
            "completed_at": datetime.now().isoformat(),
            "error": str(exc),
        })
    finally:
        remove_matching_uploads(path for path in (po_path, invoice_path, receipt_path) if path)


def remove_matching_uploads(paths: Iterable[str | Path]) -> None:
    for path in paths:
        try:
            Path(path).unlink(missing_ok=True)
        except OSError:
            logger.warning("Could not remove a temporary matching upload", exc_info=True)


@app.post("/match")
async def match_po_invoice(
    background_tasks: BackgroundTasks,
    po_file: UploadFile = File(..., description="Purchase Order PDF"),
    invoice_file: UploadFile = File(..., description="Invoice PDF"),
    receipt_file: UploadFile | None = File(None, description="Goods Receipt PDF for three-way matching"),
) -> Dict[str, Any]:
    """Start a reconciliation job. A goods receipt enables three-way matching."""
    paths = []
    job_id = create_job_id()
    try:
        documents = [po_file, invoice_file]
        if receipt_file is not None:
            documents.append(receipt_file)
        uploads = [(file.filename, validate_pdf(file, settings.max_pdf_size_mb)) for file in documents]
        temp_dir = Path(settings.temp_dir)
        for filename, content in uploads:
            paths.append(save_temp_file(content, filename, temp_dir))

        metadata = {
            "po_filename": po_file.filename,
            "invoice_filename": invoice_file.filename,
            "receipt_filename": receipt_file.filename if receipt_file is not None else None,
            "matching_mode": "THREE_WAY" if receipt_file is not None else "TWO_WAY",
        }
        match_job_storage[job_id] = {
            **metadata,
            "job_id": job_id,
            "status": JobStatus.PENDING,
            "created_at": datetime.now().isoformat(),
        }
        background_tasks.add_task(
            run_matching_background,
            job_id,
            str(paths[0]),
            po_file.filename,
            str(paths[1]),
            invoice_file.filename,
            receipt_path=str(paths[2]) if receipt_file is not None else "",
            receipt_filename=receipt_file.filename if receipt_file is not None else "",
        )
    except HTTPException:
        remove_matching_uploads(paths)
        raise
    except Exception as exc:
        remove_matching_uploads(paths)
        match_job_storage.pop(job_id, None)
        logger.error(f"Error starting match job: {exc}")
        raise HTTPException(status_code=500, detail=f"Internal error: {exc}")

    return {
        **metadata,
        "job_id": job_id,
        "status": JobStatus.PENDING,
        "message": "Matching started. Poll /match-status/{job_id} for updates.",
        "estimated_time_seconds": 60 if receipt_file is not None else 45,
    }


@app.get("/match-status/{job_id}")
async def get_match_status(job_id: str) -> Dict[str, Any]:
    """Poll the status of a PO reconciliation job."""
    if job_id not in match_job_storage:
        raise HTTPException(status_code=404, detail="Match job ID not found")

    job = match_job_storage[job_id]
    response: Dict[str, Any] = {
        "job_id":           job_id,
        "status":           job["status"],
        "po_filename":      job["po_filename"],
        "invoice_filename": job["invoice_filename"],
        "receipt_filename": job.get("receipt_filename"),
        "matching_mode": job.get("matching_mode", "TWO_WAY"),
        "created_at":       job["created_at"],
    }
    if job["status"] == JobStatus.COMPLETED:
        response["completed_at"] = job["completed_at"]
        response["result_available"] = True
        # Include the headline fields so the caller doesn't always need /match-result
        mr = (job.get("result") or {}).get("matching_result", {})
        response["match_status"]      = mr.get("match_status")
        response["overall_confidence"] = mr.get("overall_confidence")
        response["line_coverage"] = mr.get("line_coverage")
        response["recommendation"]    = mr.get("recommendation")
    elif job["status"] == JobStatus.FAILED:
        response["completed_at"] = job.get("completed_at")
        response["error"]        = job.get("error")

    return response


@app.get("/match-result/{job_id}")
async def get_match_result(job_id: str) -> Dict[str, Any]:
    """Retrieve the full reconciliation report for a completed matching job."""
    if job_id not in match_job_storage:
        raise HTTPException(status_code=404, detail="Match job ID not found")

    job = match_job_storage[job_id]
    if job["status"] != JobStatus.COMPLETED:
        raise HTTPException(
            status_code=400,
            detail=f"Job is '{job['status']}'. Only COMPLETED jobs have results.",
        )

    result = job["result"].copy()
    result["job_metadata"] = {
        "job_id":           job_id,
        "po_filename":      job["po_filename"],
        "invoice_filename": job["invoice_filename"],
        "receipt_filename": job.get("receipt_filename"),
        "matching_mode": job.get("matching_mode", "TWO_WAY"),
        "created_at":       job["created_at"],
        "completed_at":     job["completed_at"],
    }
    return result


@app.get("/health")
async def health_check() -> Dict[str, Any]:
    """Endpoint de salud para monitoreo."""
    db_healthy = await db_manager.verificar_conexion() if db_manager else False
    
    return {
        "status": "healthy" if db_healthy else "degraded",
        "timestamp": datetime.now().isoformat(),
        "database": "connected" if db_healthy else "disconnected",
        "active_jobs": len([j for j in job_storage.values() if j["status"] in [JobStatus.PENDING, JobStatus.PROCESSING]]),
        "total_jobs": len(job_storage),
        "version": "2.0.0"
    }


@app.get("/statistics")
async def get_statistics() -> Dict[str, Any]:
    """
    Gets statistics of saved invoices.
    
    Returns:
        Aggregated metrics of invoices
    """
    if not db_manager:
        raise HTTPException(
            status_code=503,
            detail="Database not available"
        )
    
    try:
        stats = await db_manager.obtener_estadisticas()
        return stats
    except Exception as e:
        logger.error(f"Error getting statistics: {e}")
        raise HTTPException(status_code=500, detail=str(e))

@app.get("/knowledge-base")
async def get_knowledge_base() -> Dict[str, Any]:
    """Returns the contents of the vendor knowledge base."""
    from utils.vendor_kb import load_kb
    try:
        kb = load_kb()
        return kb
    except Exception as e:
        logger.error(f"Error reading KB: {e}")
        raise HTTPException(status_code=500, detail="Could not read Knowledge Base")

@app.get("/system-metrics")
async def get_system_metrics() -> Dict[str, Any]:
    """Returns estimated ROI and telemetry metrics."""
    from utils.vendor_kb import load_kb
    try:
        kb = load_kb()
        vendors_mastered = len(kb)
        
        # Heuristics for the ROI banner
        tokens_saved_per_vendor_hit = 1500 
        # Assume each learned vendor has saved 5 runs on average for this demo
        total_tokens_saved = vendors_mastered * 5 * tokens_saved_per_vendor_hit
        
        return {
            "vendors_mastered": vendors_mastered,
            "tokens_saved": total_tokens_saved,
            "avg_auto_time": "0.8s" if vendors_mastered > 0 else "N/A"
        }
    except Exception as e:
        logger.error(f"Error getting system metrics: {e}")
        raise HTTPException(status_code=500, detail="Could not get system metrics")


if __name__ == "__main__":
    import uvicorn

    # Configuración para desarrollo
    uvicorn.run(
        "main:app",
        host="0.0.0.0",
        port=8000,
        reload=True,
        log_level="info"
    )
