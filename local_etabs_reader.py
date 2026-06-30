# local_etabs_reader.py
import comtypes.client
import logging
import os
import math

logger = logging.getLogger("Revit2Etabs.LocalAgent.Reader")

class LocalEtabsReader: 
    def __init__(self):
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

    def read_model(self) -> dict:
        """Lee el modelo activo de ETABS y genera el formato JSON compatible con MTWeb"""
        if not self.SapModel:
            self.connect_active_etabs()

        # Forzar unidades en metros (kN_m_C) antes de leer
        self.SapModel.SetPresentUnits(8)

        # 1. Project Info
        try:
            filename = self.SapModel.GetModelFilename()
            model_name = os.path.basename(filename).replace(".EDB", "").replace(".edb", "")
            if not model_name:
                model_name = "EtabsModel"
        except Exception:
            model_name = "EtabsModel"

        project_info = {
            "name": model_name,
            "unit_system": "m",
            "discipline": "structural"
        }

        # 2. Levels (Stories)
        levels = []
        try:
            story_res = self.SapModel.Story.GetNameList()
            if isinstance(story_res, (list, tuple)) and len(story_res) >= 2 and story_res[1]:
                story_names = [name for name in story_res[1] if name]
                for name in story_names:
                    # GetElevation returns [Elevation, ret]
                    elev_res = self.SapModel.Story.GetElevation(name)
                    elevation = elev_res[0] if isinstance(elev_res, (list, tuple)) else elev_res
                    levels.append({
                        "elevation": round(elevation, 4),
                        "name": name,
                        "id": name
                    })
                levels.sort(key=lambda x: x["elevation"])
        except Exception as e:
            logger.error(f"Error al obtener niveles: {str(e)}")

        # 3. Grids
        grids = []
        try:
            gd_res = self.SapModel.DatabaseTables.GetTableForDisplayArray("Grid Definitions - Grid Lines", GroupName="")
            gdg_res = self.SapModel.DatabaseTables.GetTableForDisplayArray("Grid Definitions - General", GroupName="")

            def parse_table(res):
                if not res or len(res) < 5 or res[-1] != 0:
                    return []
                fields = res[2]
                num_cols = len(fields)
                num_rows = res[3]
                data = res[4]
                rows = []
                for r in range(num_rows):
                    row_dict = {}
                    for c in range(num_cols):
                        row_dict[fields[c]] = data[r * num_cols + c]
                    rows.append(row_dict)
                return rows

            grid_lines = parse_table(gd_res)
            grid_systems = parse_table(gdg_res)


            # Map system parameters
            systems = {}
            for sys in grid_systems:
                sys_name = sys.get("Name", "")
                if sys_name:
                    try:
                        ux = float(sys.get("Ux", "0").replace(",", "."))
                    except ValueError:
                        ux = 0.0
                    try:
                        uy = float(sys.get("Uy", "0").replace(",", "."))
                    except ValueError:
                        uy = 0.0
                    try:
                        rz = float(sys.get("Rz", "0").replace(",", "."))
                    except ValueError:
                        rz = 0.0
                    systems[sys_name] = {
                        "x0": ux,
                        "y0": uy,
                        "rz": rz
                    }

            # Group grid lines by system
            sys_grid_lines = {}
            for gl in grid_lines:
                sys_name = gl.get("Name", "")
                if sys_name not in sys_grid_lines:
                    sys_grid_lines[sys_name] = []
                sys_grid_lines[sys_name].append(gl)

            # For each system, generate segments
            for sys_name, lines in sys_grid_lines.items():
                sys_info = systems.get(sys_name, {"x0": 0.0, "y0": 0.0, "rz": 0.0})
                x0, y0, rz = sys_info["x0"], sys_info["y0"], sys_info["rz"]
                
                # Find min/max coordinates to span grid lines
                x_coords = []
                y_coords = []
                for gl in lines:
                    line_type = gl.get("LineType", "")
                    coord_str = gl.get("Ordinate", "0").replace(",", ".")
                    try:
                        coord = float(coord_str)
                    except ValueError:
                        coord = 0.0
                    if "X" in line_type:
                        x_coords.append(coord)
                    elif "Y" in line_type:
                        y_coords.append(coord)

                min_x = min(x_coords) if x_coords else -10.0
                max_x = max(x_coords) if x_coords else 10.0
                min_y = min(y_coords) if y_coords else -10.0
                max_y = max(y_coords) if y_coords else 10.0

                offset = 5.0  # extend grid lines slightly
                
                cos_t = math.cos(math.radians(rz))
                sin_t = math.sin(math.radians(rz))

                def rotate_pt(x, y):
                    xr = x0 + x * cos_t - y * sin_t
                    yr = y0 + x * sin_t + y * cos_t
                    return [round(xr, 4), round(yr, 4)]

                for gl in lines:
                    grid_id = gl.get("ID", "")
                    line_type = gl.get("LineType", "")
                    coord_str = gl.get("Ordinate", "0").replace(",", ".")
                    try:
                        coord = float(coord_str)
                    except ValueError:
                        coord = 0.0

                    if "X" in line_type:  # Vertical line (varies Y)
                        p1 = rotate_pt(coord, min_y - offset)
                        p2 = rotate_pt(coord, max_y + offset)
                    else:  # Horizontal line (varies X)
                        p1 = rotate_pt(min_x - offset, coord)
                        p2 = rotate_pt(max_x + offset, coord)

                    grids.append({
                        "name": grid_id,
                        "p1": p1,
                        "p2": p2
                    })
        except Exception as e:
            logger.error(f"Error al obtener grillas: {str(e)}")

        # 4. Sections
        sections_dict = {}
        # Pre-query frame section geometry
        try:
            frame_sec_res = self.SapModel.PropFrame.GetNameList()
            if isinstance(frame_sec_res, (list, tuple)) and len(frame_sec_res) >= 2 and frame_sec_res[1]:
                for sec_name in frame_sec_res[1]:
                    if not sec_name:
                        continue
                    # Check if Rectangle
                    rect_res = self.SapModel.PropFrame.GetRectangle(sec_name)
                    if isinstance(rect_res, (list, tuple)) and len(rect_res) >= 3 and rect_res[-1] == 0:
                        mat_prop, depth, width = rect_res[0], rect_res[1], rect_res[2]
                        try:
                            val_depth = float(depth)
                            val_width = float(width)
                        except (ValueError, TypeError):
                            val_depth = 0.0
                            val_width = 0.0
                        sections_dict[sec_name] = {
                            "code_name": sec_name,
                            "type": "Frame",
                            "shape": "Rectangle",
                            "parameters": {
                                "height": round(val_depth, 4),
                                "width": round(val_width, 4)
                            },
                            "material": mat_prop
                        }
                        continue
                    # Check if Circle
                    circ_res = self.SapModel.PropFrame.GetCircle(sec_name)
                    if isinstance(circ_res, (list, tuple)) and len(circ_res) >= 2 and circ_res[-1] == 0:
                        mat_prop, diameter = circ_res[0], circ_res[1]
                        try:
                            val_diameter = float(diameter)
                        except (ValueError, TypeError):
                            val_diameter = 0.0
                        sections_dict[sec_name] = {
                            "code_name": sec_name,
                            "type": "Frame",
                            "shape": "Circle",
                            "parameters": {
                                "diameter": round(val_diameter, 4),
                                "height": round(val_diameter, 4),
                                "width": round(val_diameter, 4)
                            },
                            "material": mat_prop
                        }
        except Exception as e:
            logger.error(f"Error al pre-consultar secciones de frame: {str(e)}")

        # Pre-query area section geometry (Wall/Slab)
        try:
            area_sec_res = self.SapModel.PropArea.GetNameList()
            if isinstance(area_sec_res, (list, tuple)) and len(area_sec_res) >= 2 and area_sec_res[1]:
                for sec_name in area_sec_res[1]:
                    if not sec_name:
                        continue
                    # Check if Wall
                    wall_res = self.SapModel.PropArea.GetWall(sec_name)
                    if isinstance(wall_res, (list, tuple)) and len(wall_res) >= 4 and wall_res[-1] == 0:
                        mat_prop, thickness = wall_res[2], wall_res[3]
                        try:
                            val_thickness = float(thickness)
                        except (ValueError, TypeError):
                            val_thickness = 0.0
                        sections_dict[sec_name] = {
                            "code_name": sec_name,
                            "type": "Wall",
                            "parameters": {
                                "thickness": round(val_thickness, 4)
                            },
                            "material": mat_prop
                        }
                        continue
                    # Check if Slab
                    slab_res = self.SapModel.PropArea.GetSlab(sec_name)
                    if isinstance(slab_res, (list, tuple)) and len(slab_res) >= 4 and slab_res[-1] == 0:
                        mat_prop, thickness = slab_res[2], slab_res[3]
                        try:
                            val_thickness = float(thickness)
                        except (ValueError, TypeError):
                            val_thickness = 0.0
                        sections_dict[sec_name] = {
                            "code_name": sec_name,
                            "type": "Slab",
                            "parameters": {
                                "thickness": round(val_thickness, 4)
                            },
                            "material": mat_prop
                        }
        except Exception as e:
            logger.error(f"Error al pre-consultar secciones de area: {str(e)}")

        # 5. Elements (beams, columns, walls, slabs)
        beams = []
        columns = []
        walls = []
        slabs = []

        # Frames (Beams / Columns)
        try:
            frame_names_res = self.SapModel.FrameObj.GetNameList()
            if isinstance(frame_names_res, (list, tuple)) and len(frame_names_res) >= 2 and frame_names_res[1]:
                for frame_name in frame_names_res[1]:
                    if not frame_name:
                        continue
                    # Get points
                    pts_res = self.SapModel.FrameObj.GetPoints(frame_name)
                    if not isinstance(pts_res, (list, tuple)) or len(pts_res) < 2 or pts_res[-1] != 0:
                        continue
                    pt1_name, pt2_name = pts_res[0], pts_res[1]

                    # Get coordinates
                    pt1_coord = self.SapModel.PointObj.GetCoordCartesian(pt1_name)
                    pt2_coord = self.SapModel.PointObj.GetCoordCartesian(pt2_name)
                    if not isinstance(pt1_coord, (list, tuple)) or not isinstance(pt2_coord, (list, tuple)):
                        continue
                    p1 = [round(pt1_coord[0], 4), round(pt1_coord[1], 4), round(pt1_coord[2], 4)]
                    p2 = [round(pt2_coord[0], 4), round(pt2_coord[1], 4), round(pt2_coord[2], 4)]

                    # Get section
                    sec_res = self.SapModel.FrameObj.GetSection(frame_name)
                    sec_name = sec_res[0] if isinstance(sec_res, (list, tuple)) else sec_res
                    
                    # Get story (level)
                    lbl_res = self.SapModel.FrameObj.GetLabelFromName(frame_name)
                    story_name = lbl_res[1] if isinstance(lbl_res, (list, tuple)) and len(lbl_res) >= 2 else "L1"

                    # Determine if beam or column
                    zi, zj = p1[2], p2[2]
                    is_beam = abs(zi - zj) <= 0.001

                    # Ensure points are ordered from left to right, or bottom to top
                    if p2[0] < p1[0]:
                        p1, p2 = p2, p1
                    elif p1[0] == p2[0]:
                        if p2[1] < p1[1]:
                            p1, p2 = p2, p1

                    element_data = {
                        "revit_id": frame_name,
                        "section": sec_name,
                        "level": story_name,
                        "location": {
                            "start": p1,
                            "end": p2
                        }
                    }

                    if is_beam:
                        beams.append(element_data)
                    else:
                        columns.append(element_data)
        except Exception as e:
            logger.error(f"Error al leer elementos frame: {str(e)}")

        # Areas (Walls / Slabs)
        try:
            area_names_res = self.SapModel.AreaObj.GetNameList()
            if isinstance(area_names_res, (list, tuple)) and len(area_names_res) >= 2 and area_names_res[1]:
                for area_name in area_names_res[1]:
                    if not area_name:
                        continue
                    # Get points
                    pts_res = self.SapModel.AreaObj.GetPoints(area_name)
                    if not isinstance(pts_res, (list, tuple)) or len(pts_res) < 2 or pts_res[-1] != 0:
                        continue
                    pt_names = pts_res[1]

                    # Get coordinates
                    points = []
                    for pt_name in pt_names:
                        coord = self.SapModel.PointObj.GetCoordCartesian(pt_name)
                        if isinstance(coord, (list, tuple)):
                            points.append([round(coord[0], 4), round(coord[1], 4), round(coord[2], 4)])

                    if not points:
                        continue

                    # Get section
                    sec_res = self.SapModel.AreaObj.GetProperty(area_name)
                    sec_name = sec_res[0] if isinstance(sec_res, (list, tuple)) else sec_res

                    # Get story (level)
                    lbl_res = self.SapModel.AreaObj.GetLabelFromName(area_name)
                    story_name = lbl_res[1] if isinstance(lbl_res, (list, tuple)) and len(lbl_res) >= 2 else "L1"

                    # Determine if Wall or Slab based on section name
                    sec_info = sections_dict.get(sec_name, {})
                    is_wall = sec_info.get("type", "Wall") == "Wall"

                    if is_wall:
                        # Wall height = max Z - min Z
                        z_coords = [p[2] for p in points]
                        height = max(z_coords) - min(z_coords) if z_coords else 0.0
                        walls.append({
                            "revit_id": area_name,
                            "section": sec_name,
                            "level": story_name,
                            "location": {
                                "outline": points,
                                "height": round(height, 4),
                                "openings": []
                            }
                        })
                    else:
                        slabs.append({
                            "revit_id": area_name,
                            "section": sec_name,
                            "level": story_name,
                            "location": {
                                "outline": points,
                                "openings": []
                            }
                        })
        except Exception as e:
            logger.error(f"Error al leer elementos area: {str(e)}")

        # Build final JSON data structure
        sections_list = list(sections_dict.values())

        model_data = {
            "project_info": project_info,
            "levels": levels,
            "grids": grids,
            "sections": sections_list,
            "elements": {
                "beams": beams,
                "columns": columns,
                "walls": walls,
                "slabs": slabs
            }
        }

        return model_data