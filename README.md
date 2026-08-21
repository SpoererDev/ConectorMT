# ConectorMT

Agente local para que MTWeb pueda leer modelos desde Revit/ETABS y escribir el
modelo procesado en una instancia activa de ETABS. Debe ejecutarse en Windows,
en la misma máquina donde están abiertas las aplicaciones de Autodesk/CSI.

## Ejecución

```powershell
python -m pip install -r requirements.txt
python agent_server.py
```

El agente escucha exclusivamente en `http://127.0.0.1:18290`.

Por defecto acepta la interfaz local de Vite y despliegues de Vercel cuyo nombre
de proyecto comienza con `mtweb`. Para un dominio personalizado, define
`MTWEB_ALLOWED_ORIGINS` como una lista separada por comas antes de iniciar el
agente. También puedes reemplazar el patrón con `MTWEB_ORIGIN_REGEX`.
