# local_etabs_writer.py
import comtypes.client
import logging

logger = logging.getLogger("Revit2Etabs.LocalAgent.Writer")

class LocalEtabsWriter:
    def __init__(self, model_json: dict):
        self.data = model_json
        self.SapModel = None

    def connect_active_etabs(self):
        """Se engancha a la sesión activa de ETABS en Windows"""
        try:
            myEtabsObject = comtypes.client.GetActiveObject("CSI.ETABS.API.ETABSObject")
            self.SapModel = myEtabsObject.SapModel
            self.SapModel.SetPresentUnits(8) # Forzar unidades en metros (kN_m_C)
            return self.SapModel
        except Exception as e:
            raise ConnectionError("No se encontró ninguna instancia abierta de ETABS. Por favor, abre el programa.") from e

    def write_all(self):
        """Ejecuta el pipeline de dibujo respetando el orden estricto de ETABS"""
        if not self.SapModel:
            self.connect_active_etabs()

        # Almacén de métricas para reportar éxito a la web
        summary = {"stories": 0, "materials": 0, "sections": 0, "frames": 0, "shells": 0}

        # 1. Crear Materiales y Secciones
        summary["materials"] = self._write_materials()
        summary["sections"] = self._write_sections()
        
        # 2. Configurar Niveles
        summary["stories"] = self._write_stories()
        
        # 3. Dibujar Geometría Lineal y de Área
        counts = self._write_elements()
        summary["frames"] = counts["frames"]
        summary["shells"] = counts["shells"]

        # Refrescar la vista en la interfaz de ETABS
        self.SapModel.View.RefreshView(0, False)
        return summary

    def _write_materials(self):
        materials_list = self.data.get("materials", [])
        for mat in materials_list:
            # Ejemplo simplificado API ETABS: SapModel.PropMaterial.SetMaterial(...)
            # Aquí usas los comandos de tu antiguo Material / Section object
            pass
        return len(materials_list)

    def _write_sections(self):
        sections_dict = self.data.get("sections", {})
        for sec_name, sec_info in sections_dict.items():
            # Inyectar FrameSections o ShellSections usando la API COM
            # SapModel.PropFrame.SetRectangle(...)
            pass
        return len(sections_dict)

    def _write_stories(self):
        stories_list = self.data.get("stories", [])
        if not stories_list:
            return 0
        
        # Mapeo directo a la API de ETABS para configurar niveles
        # Usando los nombres y elevaciones que vienen en el JSON
        for story in stories_list:
            # Tu lógica equivalente de self.model.story_manager.to_etabs_commands
            pass
        return len(stories_list)

    def _write_elements(self):
        frame_count = 0
        shell_count = 0

        # --- DIBUJAR VIGAS Y COLUMNAS ---
        # En la web recolectamos las vigas/columnas ya optimizadas con sus coordenadas directas
        beams = self.data.get("beams", [])
        for b in beams:
            # b["p1"] -> [x1, y1, z1] | b["p2"] -> [x2, y2, z2]
            p1, p2 = b["p1"], b["p2"]
            section_name = b["section"]
            
            # Inyección atómica por coordenadas a través del SapModel de la API COM
            # Reemplaza el polimorfismo previo de b.to_etabs_command() por la ejecución directa
            ret = self.SapModel.FrameObj.AddByCoord(
                p1[0], p1[1], p1[2],
                p2[0], p2[1], p2[2],
                "", section_name, "None"
            )
            if ret[3] == 0: # Éxito en la API de CSI
                frame_count += 1

        # Mismo procedimiento para columnas
        columns = self.data.get("columns", [])
        for col in columns:
            p1, p2 = col["p1"], col["p2"]
            section_name = col["section"]
            ret = self.SapModel.FrameObj.AddByCoord(p1[0], p1[1], p1[2], p2[0], p2[1], p2[2], "", section_name, "None")
            if ret[3] == 0: frame_count += 1

        # --- DIBUJAR MUROS Y LOSAS (SHELLS) ---
        walls = self.data.get("walls", [])
        for w in walls:
            # w["points"] -> Lista de puntos [[x1,y1,z1], [x2,y2,z2]...] que componen el polígono analítico
            pts = w["points"]
            section_name = w["section"]
            
            # Convertimos la lista de puntos a arrays planos requeridos por comtypes API de ETABS
            x_coords = [p[0] for p in pts]
            y_coords = [p[1] for p in pts]
            z_coords = [p[2] for p in pts]
            
            ret = self.SapModel.AreaObj.AddByCoord(
                len(pts), x_coords, y_coords, z_coords, 
                "", section_name, "None"
            )
            if ret[4] == 0:
                shell_count += 1

        return {"frames": frame_count, "shells": shell_count}