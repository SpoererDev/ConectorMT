# agent_server.py
from fastapi import FastAPI, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel
import uvicorn
import logging
import json
import os

# Importamos nuestro escritor adaptado a la Web
from local_etabs_writer import LocalEtabsWriter
from local_etabs_reader import LocalEtabsReader

# Configuración de logs local
logging.basicConfig(level=logging.INFO)
logger = logging.getLogger("Revit2Etabs.LocalAgent")

app = FastAPI(title="Revit2Etabs Local Loopback Agent")

local_origins = [
    "http://localhost:5173",
    "http://127.0.0.1:5173",
]
configured_origins = [
    origin.strip()
    for origin in os.getenv("MTWEB_ALLOWED_ORIGINS", "").split(",")
    if origin.strip()
]

app.add_middleware(
    CORSMiddleware,
    allow_origins=[*local_origins, *configured_origins],
    allow_origin_regex=os.getenv(
        "MTWEB_ORIGIN_REGEX",
        r"^https://mtweb(?:-[a-z0-9-]+)*\.vercel\.app$",
    ),
    allow_credentials=False,
    allow_methods=["GET", "POST", "OPTIONS"],
    allow_headers=["Content-Type"],
)


@app.middleware("http")
async def allow_private_network_preflight(request: Request, call_next):
    """Autoriza el preflight de navegadores que protegen el acceso a loopback."""
    response = await call_next(request)
    if request.headers.get("access-control-request-private-network") == "true":
        response.headers["Access-Control-Allow-Private-Network"] = "true"
    return response

# Estructura básica esperada para el modelado
class ModelPayload(BaseModel):
    modelData: dict  # El JSON con la geometría final optimizada
    exportMaterials: bool = False
    modifySectionNames: bool = True

@app.get("/api/status")
async def get_status():
    """Permite a la web saber si el conector está corriendo en segundo plano"""
    return {"status": "online", "message": "Agente Local activo y escuchando."}

@app.post("/api/saveRevit")
async def save_revit(payload: dict):
    """Recibe el JSON de Revit y lo guarda en disco"""
    try:
        cur_dir = os.path.dirname(__file__)
        output_path = os.path.join(cur_dir, "revit_model.json")
        with open(output_path, "w", encoding="utf-8") as f:
            json.dump(payload, f, ensure_ascii=False, indent=4)
        logger.info(f"Revit JSON saved successfully to {output_path}")
        return {"status": "success", "message": "JSON de Revit guardado en el servidor.", "path": output_path}
    except Exception as e:
        logger.error(f"Error al guardar el JSON de Revit: {str(e)}")
        raise HTTPException(status_code=500, detail=f"No se pudo guardar el JSON de Revit: {str(e)}")

@app.get("/api/getRevit")
async def get_revit():
    """Entrega el JSON de Revit guardado anteriormente"""
    cur_dir = os.path.dirname(__file__)
    file_path = os.path.join(cur_dir, "revit_model.json")
    logger.info(f"LEYENDO EL JSON en {file_path}")
    if not os.path.exists(file_path):
        raise HTTPException(
            status_code=404, 
            detail="Aún no se ha exportado el modelo desde Revit."
        )
    try:
        with open(file_path, "r", encoding="utf-8") as f:
            data = json.load(f)
        return data
    except Exception as e:
        logger.error(f"Error al leer el archivo JSON de Revit: {str(e)}")
        raise HTTPException(status_code=500, detail=f"Error al leer el modelo: {str(e)}")

@app.get("/api/getEtabs")
async def get_etabs():
    """Conecta a ETABS, lee el modelo activo y lo retorna en formato JSON de MTWeb"""
    logger.info("Petición GET /api/getEtabs recibida.")
    try:
        reader = LocalEtabsReader()
        model_data = reader.read_model()
        return model_data
    except ConnectionError as ce:
        raise HTTPException(status_code=400, detail=str(ce))
    except Exception as e:
        logger.error("Error al leer el modelo de ETABS", exc_info=True)
        raise HTTPException(status_code=500, detail=f"Error al leer el modelo de ETABS: {str(e)}")

@app.post("/api/connect")
async def connect_etabs():
    """Prueba si hay una instancia de ETABS abierta en Windows"""
    try:
        writer = LocalEtabsWriter(model_json={})
        sap_model = writer.connect_active_etabs()
        if sap_model:
            return {"status": "success", "message": "Enganchado exitosamente a la instancia de ETABS activa."}
    except ConnectionError as ce:
        raise HTTPException(status_code=400, detail=str(ce))
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Error inesperado: {str(e)}")

@app.post("/api/modelar")
async def ejecutar_modelado(payload: ModelPayload):
    """Recibe el JSON definitivo e inyecta la estructura en ETABS"""
    logger.info("Petición de modelado recibida desde la Web.")
    try:
        writer = LocalEtabsWriter(
            model_json=payload.modelData,
            export_materials=payload.exportMaterials,
            modify_section_names=payload.modifySectionNames
        )
        
        # Ejecuta el dibujo secuencial en ETABS
        summary = writer.write_all()
        
        return {"status": "success", "message": "Modelo generado con éxito", "summary": summary}
    except ConnectionError as ce:
        raise HTTPException(status_code=400, detail=str(ce))
    except Exception as e:
        logger.error("Error durante el modelado", exc_info=True)
        raise HTTPException(status_code=500, detail=f"Fallo en la inyección de ETABS: {str(e)}")

if __name__ == "__main__":
    # Corremos el servidor en el puerto exclusivo 18290
    uvicorn.run(app, host="127.0.0.1", port=18290)
