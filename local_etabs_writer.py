# local_etabs_writer.py
import comtypes.client
import logging
import math

logger = logging.getLogger("Revit2Etabs.LocalAgent.Writer")

class LocalEtabsWriter:
    def __init__(self, model_json: dict, export_materials: bool = False, modify_section_names: bool = True):
        self.data = model_json
        self.export_materials = export_materials
        self.modify_section_names = modify_section_names
        self.section_name_map = {}
        self.SapModel = None

    def _get_existing_materials(self):
        try:
            res = self.SapModel.PropMaterial.GetNameList()
            if isinstance(res, (list, tuple)) and len(res) >= 2:
                return [name for name in res[1] if name]
        except Exception as e:
            logger.warning(f"No se pudieron obtener materiales con GetNameList: {str(e)}")
        return self._get_existing_items_from_table("Material List", "Material")

    def _get_existing_frame_sections(self):
        try:
            res = self.SapModel.PropFrame.GetNameList()
            if isinstance(res, (list, tuple)) and len(res) >= 2:
                return [name for name in res[1] if name]
        except Exception:
            pass
        return self._get_existing_items_from_table("Frame Section Property Definitions - Concrete Rectangular", "Name")

    def _get_existing_wall_sections(self):
        try:
            res = self.SapModel.PropArea.GetNameList()
            if isinstance(res, (list, tuple)) and len(res) >= 2:
                return [name for name in res[1] if name]
        except Exception:
            pass
        return self._get_existing_items_from_table("Wall Property Definitions - Specified", "Name")

    def _get_existing_slab_sections(self):
        try:
            res = self.SapModel.PropArea.GetNameList()
            if isinstance(res, (list, tuple)) and len(res) >= 2:
                return [name for name in res[1] if name]
        except Exception:
            pass
        return self._get_existing_items_from_table("Slab Property Definitions", "Name")

    def _get_existing_items_from_table(self, table_key, column_name):
        try:
            res = self.SapModel.DatabaseTables.GetTableForDisplayArray(table_key, GroupName="")
            if res and len(res) >= 5:
                cols, n_rows, rows = res[2], res[3], res[4]
                if column_name in cols:
                    col_idx = cols.index(column_name)
                    return [rows[i * len(cols) + col_idx] for i in range(n_rows)]
        except Exception as e:
            logger.warning(f"Error al consultar la tabla {table_key}: {str(e)}")
        return []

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
        existing_materials = self._get_existing_materials()
        
        # Si no exportamos materiales, nos aseguramos de que "H30" esté creado en el modelo
        if not self.export_materials:
            if "H30" not in existing_materials:
                try:
                    # 2 = Concrete
                    ret = self.SapModel.PropMaterial.SetMaterial("H30", 2)
                    if ret == 0:
                        return 1
                except Exception as e:
                    logger.error(f"Error al definir material por defecto H30: {str(e)}")
            return 0
            
        materials_list = self.data.get("materials", [])
        created_count = 0
        for mat in materials_list:
            mat_name = mat.get("name")
            if not mat_name:
                continue
            # No sobreescribir material existente
            if mat_name in existing_materials:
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
        
        # Obtener secciones existentes para no duplicar/sobreescribir
        existing_frames = self._get_existing_frame_sections()
        existing_walls = self._get_existing_wall_sections()
        existing_slabs = self._get_existing_slab_sections()
        
        # Llevar registro de las secciones creadas/procesadas en este bucle
        defined_in_this_run = set()
        
        for sec_name, sec_info in sections_dict.items():
            sec_type = sec_info.get("type")
            mat_name = "H30" if not self.export_materials else sec_info.get("material", "H30")
            params = sec_info.get("parameters", {})
            
            # Si Modificar Nombre Secciones: es True, modificar nombres segun criterio
            if self.modify_section_names:
                if sec_type == 'Frame':
                    width = params.get("width", 0.2)
                    height = params.get("height", 0.6)
                    new_name = f"V-{int(width*100)}/{int(height*100)}"
                elif sec_type == 'Wall':
                    thickness = params.get("thickness", 0.2)
                    new_name = f"M-{int(thickness*100)}"
                elif sec_type == 'Slab':
                    thickness = params.get("thickness", 0.15)
                    new_name = f"L-{int(thickness*100)}"
                else:
                    new_name = sec_name
            else:
                new_name = sec_name
                
            # Mapear siempre el nombre original al nuevo para elements
            self.section_name_map[sec_name] = new_name
            
            # Verificar si ya existe en ETABS o fue definido en este bucle
            if sec_type == 'Frame':
                if new_name in existing_frames or new_name in defined_in_this_run:
                    if new_name not in defined_in_this_run:
                        created_count += 1
                        defined_in_this_run.add(new_name)
                    continue
            elif sec_type == 'Wall':
                if new_name in existing_walls or new_name in defined_in_this_run:
                    if new_name not in defined_in_this_run:
                        created_count += 1
                        defined_in_this_run.add(new_name)
                    continue
            elif sec_type == 'Slab':
                if new_name in existing_slabs or new_name in defined_in_this_run:
                    if new_name not in defined_in_this_run:
                        created_count += 1
                        defined_in_this_run.add(new_name)
                    continue
                    
            try:
                ret = -1
                if sec_type == 'Frame':
                    width = params.get("width", 0.2)
                    height = params.get("height", 0.6)
                    # En ETABS: SetRectangle(Name, MatProp, Depth, Width)
                    ret = self.SapModel.PropFrame.SetRectangle(new_name, mat_name, height, width)
                    if ret == 0:
                        try:
                            self.SapModel.PropFrame.SetModifiers(new_name, [1.0, 1.0, 1.0, 0.0, 1.0, 1.0, 1.0, 1.0])
                            self.SapModel.PropFrame.SetRebarBeam(new_name, mat_name, mat_name, 0.04, 0.04, 0, 0, 0, 0)
                        except Exception:
                            pass
                elif sec_type == 'Wall':
                    thickness = params.get("thickness", 0.2)
                    ret = self.SapModel.PropArea.SetWall(new_name, 1, 1, mat_name, thickness)
                elif sec_type == 'Slab':
                    thickness = params.get("thickness", 0.15)
                    ret = self.SapModel.PropArea.SetSlab(new_name, 0, 1, mat_name, thickness)
                
                if ret == 0:
                    created_count += 1
                    defined_in_this_run.add(new_name)
            except Exception as e:
                logger.error(f"Error al definir sección {new_name} (original: {sec_name}): {str(e)}")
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

    #def _write_elements(self):
    #    frame_count = 0
    #    shell_count = 0
#
    #    # --- DIBUJAR VIGAS Y COLUMNAS ---
    #    # En la web recolectamos las vigas/columnas ya optimizadas con sus coordenadas directas
    #    beams = self.data.get("beams", [])
    #    for b in beams:
    #        # b["p1"] -> [x1, y1, z1] | b["p2"] -> [x2, y2, z2]
    #        p1, p2 = b["p1"], b["p2"]
    #        section_name = b["section"]
    #        section_name = self.section_name_map.get(section_name, section_name)
    #        
    #        # Inyección atómica por coordenadas a través del SapModel de la API COM
    #        # Reemplaza el polimorfismo previo de b.to_etabs_command() por la ejecución directa
    #        ret = self.SapModel.FrameObj.AddByCoord(
    #            p1[0], p1[1], p1[2],
    #            p2[0], p2[1], p2[2],
    #            "", section_name, "None"
    #        )
    #        if self._is_success(ret): # Éxito en la API de CSI
    #            frame_count += 1
#
    #    # Mismo procedimiento para columnas
    #    columns = self.data.get("columns", [])
    #    for col in columns:
    #        p1, p2 = col["p1"], col["p2"]
    #        section_name = col["section"]
    #        section_name = self.section_name_map.get(section_name, section_name)
    #        ret = self.SapModel.FrameObj.AddByCoord(p1[0], p1[1], p1[2], p2[0], p2[1], p2[2], "", section_name, "None")
    #        if self._is_success(ret): frame_count += 1

    @staticmethod
    def _remove_duplicate_points(points, tol=1e-4):
        """Elimina puntos consecutivos duplicados o polígonos cerrados redundantemente"""
        if not points or len(points) <= 1:
            return points
        cleaned = []
        for p in points:
            if not cleaned:
                cleaned.append(p)
                continue
            prev = cleaned[-1]
            dist_sq = (p[0] - prev[0])**2 + (p[1] - prev[1])**2 + (p[2] - prev[2])**2
            if dist_sq > tol**2:
                cleaned.append(p)
        # Si el último punto es idéntico al primero, remover el último
        if len(cleaned) > 2:
            first = cleaned[0]
            last = cleaned[-1]
            dist_sq = (last[0] - first[0])**2 + (last[1] - first[1])**2 + (last[2] - first[2])**2
            if dist_sq <= tol**2:
                cleaned.pop()
        return cleaned

    @staticmethod
    def _order_points_counter_clockwise(points):
        """
        Ordena una lista de puntos 3D [[x, y, z], ...] para formar un polígono
        plano en sentido antihorario (counter-clockwise).
        
        - Muros (elementos verticales con delta Z > tol y delta XY > tol):
          Se proyectan sobre el plano de elevación local (eje longitudinal u, eje vertical v = +Z).
          El ordenamiento por atan2(v, u) creciente garantiza el recorrido continuo
          antihorario: base-izq -> base-der -> sup-der -> sup-izq.
        - Losas / Planos horizontales (delta XY > tol):
          Se proyectan en el plano XY y se ordenan por atan2(y - cy, x - cx) en sentido antihorario.
        """
        if not points or len(points) < 3:
            return points

        n = len(points)
        cx = sum(p[0] for p in points) / n
        cy = sum(p[1] for p in points) / n
        cz = sum(p[2] for p in points) / n

        min_z = min(p[2] for p in points)
        max_z = max(p[2] for p in points)
        dz = max_z - min_z

        dx_vals = [p[0] - cx for p in points]
        dy_vals = [p[1] - cy for p in points]
        max_xy_dist_sq = max(dx**2 + dy**2 for dx, dy in zip(dx_vals, dy_vals))
        d_xy = math.sqrt(max_xy_dist_sq)

        # Caso 1: Elemento Vertical (Muro)
        if dz > 1e-4 and d_xy > 1e-4:
            # Encontrar la dirección longitudinal del muro en planta (plano XY)
            best_dx, best_dy = 0.0, 0.0
            best_dist = -1.0
            for p in points:
                p_dx = p[0] - cx
                p_dy = p[1] - cy
                dist = math.hypot(p_dx, p_dy)
                if dist > best_dist:
                    best_dist = dist
                    best_dx = p_dx
                    best_dy = p_dy

            if best_dist > 1e-6:
                dir_x = best_dx / best_dist
                dir_y = best_dy / best_dist
            else:
                dir_x, dir_y = 1.0, 0.0

            # Orientación consistente: preferentemente de izq a der en el eje X (o Y si X=0)
            if dir_x < -1e-6 or (abs(dir_x) <= 1e-6 and dir_y < -1e-6):
                dir_x = -dir_x
                dir_y = -dir_y

            def get_wall_angle(p):
                u = (p[0] - cx) * dir_x + (p[1] - cy) * dir_y
                v = p[2] - cz
                return math.atan2(v, u)

            return sorted(points, key=get_wall_angle)

        # Caso 2: Elemento Horizontal (Losa / Slab)
        elif d_xy > 1e-4:
            def get_slab_angle(p):
                u = p[0] - cx
                v = p[1] - cy
                return math.atan2(v, u)

            return sorted(points, key=get_slab_angle)

        # Caso 3: Fallback general
        return points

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
            section_name = self.section_name_map.get(section_name, section_name)
            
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
            section_name = self.section_name_map.get(section_name, section_name)
            ret = self.SapModel.FrameObj.AddByCoord(p1[0], p1[1], p1[2], p2[0], p2[1], p2[2], "", section_name, "None")
            if self._is_success(ret): frame_count += 1

        # --- DIBUJAR MUROS Y LOSAS (SHELLS) ---
        walls = self.data.get("walls", [])
        for w in walls:
            # w["points"] -> Lista de puntos [[x1,y1,z1], [x2,y2,z2]...] que componen el polígono analítico
            pts = w.get("points", [])
            if not pts or len(pts) < 3:
                continue

            # 1. Eliminar duplicados iniciales
            cleaned_pts = self._remove_duplicate_points(pts)
            if len(cleaned_pts) < 3:
                continue

            # 2. Ordenar nodos estrictamente en sentido antihorario (CCW)
            ordered_pts = self._order_points_counter_clockwise(cleaned_pts)
            ordered_pts = self._remove_duplicate_points(ordered_pts)
            if len(ordered_pts) < 3:
                continue

            section_name = w.get("section", "")
            section_name = self.section_name_map.get(section_name, section_name)
            
            # Convertimos la lista de puntos a arrays planos requeridos por comtypes API de ETABS
            x_coords = [p[0] for p in ordered_pts]
            y_coords = [p[1] for p in ordered_pts]
            z_coords = [p[2] for p in ordered_pts]
            
            ret = self.SapModel.AreaObj.AddByCoord(
                len(ordered_pts), x_coords, y_coords, z_coords, 
                "", section_name, "None"
            )
            if self._is_success(ret):
                shell_count += 1

        return {"frames": frame_count, "shells": shell_count}