# local_etabs_writer.py
import comtypes.client
import logging

logger = logging.getLogger("Revit2Etabs.LocalAgent.Writer")

class LocalEtabsWriter:
    def __init__(self, model_json: dict):
        self.data = model_json
        self.SapModel = None

    def _is_success(self, ret):
        if isinstance(ret, (tuple, list)):
            return ret[-1] == 0
        return ret == 0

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
        summary = {"stories": 0, "materials": 0, "sections": 0, "frames": 0, "shells": 0, "grids": 0}

        # 1. Crear Materiales y Secciones
        summary["materials"] = self._write_materials()
        summary["sections"] = self._write_sections()
        
        # 2. Configurar Niveles y Grillas
        summary["stories"] = self._write_stories()
        summary["grids"] = self._write_grids()
        
        # 3. Dibujar Geometría Lineal y de Área
        counts = self._write_elements()
        summary["frames"] = counts["frames"]
        summary["shells"] = counts["shells"]

        # Refrescar la vista en la interfaz de ETABS
        self.SapModel.View.RefreshView(0, False)
        return summary

    def _write_materials(self):
        materials_list = self.data.get("materials", [])
        created_count = 0
        for mat in materials_list:
            mat_name = mat.get("name")
            if not mat_name:
                continue
            mat_type_str = mat.get("type", "Concrete")
            # 1 = Steel, 2 = Concrete
            mat_type = 2 if mat_type_str == 'Concrete' else 1
            
            try:
                ret = self.SapModel.PropMaterial.SetMaterial(mat_name, mat_type)
                if ret == 0:
                    created_count += 1
                    params = mat.get("parameters", {})
                    e = params.get("e")
                    v = params.get("v")
                    density = params.get("density")
                    
                    if e is not None or v is not None:
                        val_e = e if e is not None else (2e7 if mat_type == 2 else 2e8)
                        val_v = v if v is not None else (0.2 if mat_type == 2 else 0.3)
                        self.SapModel.PropMaterial.SetMPIsotropic(mat_name, val_e, val_v, 1e-5)
                        
                    if density is not None:
                        self.SapModel.PropMaterial.SetWeightAndMass(mat_name, 1, density)
            except Exception as e:
                logger.error(f"Error al definir material {mat_name}: {str(e)}")
        return created_count

    def _write_sections(self):
        sections_dict = self.data.get("sections", {})
        created_count = 0
        for sec_name, sec_info in sections_dict.items():
            sec_type = sec_info.get("type")
            mat_name = sec_info.get("material", "H30")
            params = sec_info.get("parameters", {})
            
            try:
                ret = -1
                if sec_type == 'Frame':
                    width = params.get("width", 0.2)
                    height = params.get("height", 0.6)
                    # En ETABS: SetRectangle(Name, MatProp, Depth, Width)
                    ret = self.SapModel.PropFrame.SetRectangle(sec_name, mat_name, height, width)
                    if ret == 0:
                        try:
                            self.SapModel.PropFrame.SetModifiers(sec_name, [1.0, 1.0, 1.0, 0.0, 1.0, 1.0, 1.0, 1.0])
                            self.SapModel.PropFrame.SetRebarBeam(sec_name, mat_name, mat_name, 0.04, 0.04, 0, 0, 0, 0)
                        except Exception:
                            pass
                elif sec_type == 'Wall':
                    thickness = params.get("thickness", 0.2)
                    ret = self.SapModel.PropArea.SetWall(sec_name, 1, 1, mat_name, thickness)
                elif sec_type == 'Slab':
                    thickness = params.get("thickness", 0.15)
                    ret = self.SapModel.PropArea.SetSlab(sec_name, 0, 1, mat_name, thickness)
                
                if ret == 0:
                    created_count += 1
            except Exception as e:
                logger.error(f"Error al definir sección {sec_name}: {str(e)}")
        return created_count

    def _write_stories(self):
        stories_list = self.data.get("stories", [])
        if not stories_list:
            return 0
            
        stories_list = sorted(stories_list, key=lambda s: s["elevation"])
        
        try:
            closest_idx = 0
            min_dist = float('inf')
            for i, story in enumerate(stories_list):
                if abs(story["elevation"]) < min_dist:
                    min_dist = abs(story["elevation"])
                    closest_idx = i
            
            StoryNames = []
            for i in range(1, len(stories_list)):
                if i <= closest_idx:
                    StoryNames.append(str(-(closest_idx - i + 1)))
                else:
                    StoryNames.append(str(i - closest_idx))
            
            StoryElevations = [story["elevation"] for story in stories_list]
            
            StoryHeights = []
            for i in range(1, len(stories_list)):
                height = abs(stories_list[i]["elevation"] - stories_list[i-1]["elevation"])
                StoryHeights.append(height)
                
            IsMasterStory = [False for _ in range(len(stories_list) - 1)]
            SimilarToStory = ["None" for _ in range(len(stories_list) - 1)]
            SpliceAbove = [False for _ in range(len(stories_list) - 1)]
            SpliceHeight = [0 for _ in range(len(stories_list) - 1)]
            
            ret = self.SapModel.Story.SetStories(
                StoryNames, StoryElevations, StoryHeights,
                IsMasterStory, SimilarToStory, SpliceAbove, SpliceHeight
            )
            if ret == 0:
                return len(stories_list)
        except Exception as e:
            logger.error(f"Error al configurar los niveles (stories) en ETABS: {str(e)}")
            
        return 0

    def _write_grids(self):
        grids_list = self.data.get("grids", [])
        if not grids_list:
            return 0

        try:
            # 1. Definir el Sistema de Grillas "G1" en el origen
            table_key_sys = "Grid Definitions - General"
            fields_sys = [
                'Tower', 'Name', 'Type', 'Ux', 'Uy', 'Rz', 
                'StoryRange', 'TopStory', 'BotStory', 'BubbleSize', 'Color', 'GUID'
            ]
            sys_data = ['T1', 'G1', 'Cartesian', '0', '0', '0', 'Default', '', '', '1.25', 'Gray6', '']
            
            self.SapModel.DatabaseTables.SetTableForEditingArray(
                table_key_sys,
                0,
                fields_sys,
                1,
                sys_data
            )
            
            # 2. Definir las Líneas de Grilla
            table_key_lines = "Grid Definitions - Grid Lines"
            fields_lines = [
                'Name', 'LineType', 'ID', 'Ordinate', 'Angle', 
                'X1', 'Y1', 'X2', 'Y2', 'BubbleLoc', 'Visible'
            ]
            
            grid_lines_data = []
            for grid in grids_list:
                grid_name = grid.get("name", "Grid")
                p1 = grid.get("p1", [0, 0])
                p2 = grid.get("p2", [0, 0])
                
                # Clasificar si es X o Y (Cartesiana)
                dx = p2[0] - p1[0]
                dy = p2[1] - p1[1]
                
                if abs(dx) > abs(dy):
                    # Más horizontal -> Línea de Y constante (Y Cartesian en ETABS)
                    line_type = "Y (Cartesian)"
                    ordinate = p1[1]
                else:
                    # Más vertical -> Línea de X constante (X Cartesian en ETABS)
                    line_type = "X (Cartesian)"
                    ordinate = p1[0]
                    
                # Campos: Name, LineType, ID, Ordinate, Angle, X1, Y1, X2, Y2, BubbleLoc, Visible
                grid_lines_data.extend([
                    "G1",                # Name (pertenece a G1)
                    line_type,           # LineType
                    str(grid_name),      # ID
                    str(ordinate),       # Ordinate
                    "", "", "", "", "",  # Angle, X1, Y1, X2, Y2
                    "Start",             # BubbleLoc
                    "Yes"                # Visible
                ])
                
            num_grid_lines = len(grids_list)
            self.SapModel.DatabaseTables.SetTableForEditingArray(
                table_key_lines,
                0,
                fields_lines,
                num_grid_lines,
                grid_lines_data
            )
            
            # Aplicar los cambios en la base de datos de ETABS
            self.SapModel.DatabaseTables.ApplyEditedTables(True)
            return len(grids_list)
            
        except Exception as e:
            logger.error(f"Error al escribir grillas en ETABS: {str(e)}")
            return 0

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
            if self._is_success(ret): # Éxito en la API de CSI
                frame_count += 1

        # Mismo procedimiento para columnas
        columns = self.data.get("columns", [])
        for col in columns:
            p1, p2 = col["p1"], col["p2"]
            section_name = col["section"]
            ret = self.SapModel.FrameObj.AddByCoord(p1[0], p1[1], p1[2], p2[0], p2[1], p2[2], "", section_name, "None")
            if self._is_success(ret): frame_count += 1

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
            if self._is_success(ret):
                shell_count += 1

        return {"frames": frame_count, "shells": shell_count}