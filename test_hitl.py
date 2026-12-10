import requests
import time
import json
import os

API_URL = "http://localhost:8000"

def main():
    print("1. Subiendo archivo OD435105401090236100.pdf...")
    with open("OD435105401090236100.pdf", "rb") as f:
        resp = requests.post(f"{API_URL}/upload", files={"file": f})
    
    if resp.status_code != 200:
        print(f"Error subiendo: {resp.text}")
        return
        
    job_id = resp.json()["job_id"]
    print(f"Job ID: {job_id}")
    
    print("2. Esperando procesamiento (puede tomar unos segundos)...")
    while True:
        status_resp = requests.get(f"{API_URL}/status/{job_id}").json()
        status = status_resp["status"]
        if status == "COMPLETED":
            print("Procesamiento completado.")
            break
        elif status == "FAILED":
            print("Procesamiento falló.")
            return
        time.sleep(2)
        
    print("3. Obteniendo resultados...")
    result_resp = requests.get(f"{API_URL}/result/{job_id}").json()
    extracted = result_resp.get("extracted_data", {})
    
    print(f"Vendedor detectado originalmente: {extracted.get('seller_gstin')}")
    
    # Simular una corrección manual
    print("4. Simulando corrección del usuario...")
    extracted["seller_gstin"] = "09AABCF8078M1ZZ_HITL_TEST" # Fake GSTIN to see new rules
    extracted["total"] = 99999.99 # Un cambio obvio
    
    print("5. Enviando corrección a /learn-from-correction...")
    learn_resp = requests.post(f"{API_URL}/learn-from-correction", json={
        "job_id": job_id,
        "corrected_data": extracted
    })
    
    print(f"Respuesta de aprendizaje: {learn_resp.json()}")
    print("Revisar logs del backend para ver si se guardó el perfil.")

if __name__ == "__main__":
    main()
