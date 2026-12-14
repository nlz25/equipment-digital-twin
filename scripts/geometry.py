"""Read assembly occurrences without fusing solids. All returned coordinates are in mm."""

from dataclasses import dataclass

import numpy as np


@dataclass
class Part:
    path: str
    labels: list
    kind: str
    vertices: np.ndarray
    normals: np.ndarray
    triangles: np.ndarray
    bounds: np.ndarray
    valid: object = None
    rgb: object = None
    cylinders: object = None


def surfaces(shape, chord, angle, key):
    from OCP.BRep import BRep_Tool
    from OCP.BRepLib import BRepLib_ToolTriangulatedShape
    from OCP.BRepMesh import BRepMesh_IncrementalMesh
    from OCP.TopAbs import TopAbs_FACE, TopAbs_REVERSED
    from OCP.TopExp import TopExp_Explorer
    from OCP.TopLoc import TopLoc_Location
    from OCP.TopoDS import TopoDS

    mesh = BRepMesh_IncrementalMesh(shape, chord, False, angle, False)
    if not mesh.IsDone():
        raise ValueError(f"{key} could not be tessellated")
    it = TopExp_Explorer(shape, TopAbs_FACE)
    xyz, normals, faces = [], [], []
    while it.More():
        face = TopoDS.Face(it.Current())
        it.Next()
        transform = TopLoc_Location()
        tri = BRep_Tool.Triangulation_s(face, transform)
        if not tri or not tri.NbTriangles():
            raise ValueError(f"{key} has a face without triangles. Inspect and repair a copy.")
        BRepLib_ToolTriangulatedShape.ComputeNormals_s(face, tri)
        tr = transform.Transformation()
        reverse = face.Orientation() == TopAbs_REVERSED
        flip = reverse != tr.IsNegative()
        base = len(xyz) - 1
        for j in range(1, tri.NbNodes() + 1):
            xyz.append(tri.Node(j).Transformed(tr).Coord())
            n = tri.Normal(j).Transformed(tr)
            if reverse:
                n.Reverse()
            normals.append(n.Coord())
        for j in range(1, tri.NbTriangles() + 1):
            a, b, c = tri.Triangle(j).Get()
            if flip:
                b, c = c, b
            faces.append((base + a, base + b, base + c))
    if not faces:
        return None
    return np.asarray(xyz), np.asarray(normals), np.asarray(faces)


def cylinder_surfaces(shape):
    """Measure finite cylindrical patches, not inferred hole types or threading."""
    from OCP.BRepAdaptor import BRepAdaptor_Surface
    from OCP.GeomAbs import GeomAbs_Cylinder
    from OCP.TopAbs import TopAbs_FACE
    from OCP.TopExp import TopExp_Explorer
    from OCP.TopoDS import TopoDS

    it = TopExp_Explorer(shape, TopAbs_FACE)
    index = 0
    while it.More():
        f = TopoDS.Face(it.Current())
        index += 1
        it.Next()
        surface = BRepAdaptor_Surface(f, True)
        if surface.GetType() != GeomAbs_Cylinder:
            continue
        cyl = surface.Cylinder()
        p = np.array(cyl.Location().Coord())
        axis = np.array(cyl.Axis().Direction().Coord())
        start, end = surface.FirstVParameter(), surface.LastVParameter()
        sweep = np.rad2deg(surface.LastUParameter() - surface.FirstUParameter())
        yield dict(
            face=index,
            diameter_mm=round(2 * cyl.Radius(), 7),
            axis=axis,
            axis_start_mm=p + axis * start,
            axis_end_mm=p + axis * end,
            u_span_deg=round(float(sweep), 6),
            v_span_mm=round(end - start, 7),
        )


def cad_parts(filename, chord, angle, warnings, inspect_only=False):
    from OCP.Bnd import Bnd_Box
    from OCP.BRepBndLib import BRepBndLib
    from OCP.BRepCheck import BRepCheck_Analyzer
    from OCP.collections import Sequence_TDF_Label
    from OCP.IFSelect import IFSelect_RetDone
    from OCP.IGESCAFControl import IGESCAFControl_Reader
    from OCP.Interface import Interface_Static
    from OCP.Quantity import Quantity_Color, Quantity_TOC_sRGB
    from OCP.STEPCAFControl import STEPCAFControl_Reader
    from OCP.TCollection import TCollection_ExtendedString
    from OCP.TDataStd import TDataStd_Name
    from OCP.TDF import TDF_Label
    from OCP.TDocStd import TDocStd_Document
    from OCP.TopAbs import (
        TopAbs_COMPOUND,
        TopAbs_COMPSOLID,
        TopAbs_FACE,
        TopAbs_SHELL,
        TopAbs_SOLID,
    )
    from OCP.TopLoc import TopLoc_Location
    from OCP.TopoDS import TopoDS_Iterator
    from OCP.XCAFDoc import XCAFDoc_ColorGen, XCAFDoc_ColorSurf, XCAFDoc_DocumentTool

    step = filename.suffix.lower() in (".step", ".stp")
    doc = TDocStd_Document(TCollection_ExtendedString("BinXCAF"))
    reader = STEPCAFControl_Reader() if step else IGESCAFControl_Reader()
    reader.SetNameMode(True)
    reader.SetColorMode(True)
    Interface_Static.SetCVal_s("xstep.cascade.unit", "MM")
    if step:
        # Legacy exports from Chinese installations often use local bytes in FILE_NAME.
        with filename.open("rb") as fp:
            header = fp.read(65536).split(b"ENDSEC;", 1)[0]
        encoding = "UTF8"
        try:
            header.decode("utf-8")
        except UnicodeDecodeError:
            try:
                header.decode("gbk")
                encoding = "GB"
            except UnicodeDecodeError:
                warnings.append("Unknown STEP name encoding. Confirm labels against the part tree.")
        Interface_Static.SetCVal_s("read.step.codepage", encoding)
    if reader.ReadFile(str(filename)) != IFSelect_RetDone:
        raise ValueError(
            "Open CASCADE could not read the source. Verify it is a complete CAD file."
        )
    if step:
        reader.ChangeReader().SetSystemLengthUnit(1.0)
    if not reader.Transfer(doc):
        raise ValueError("No transferable shapes")
    shapes = XCAFDoc_DocumentTool.ShapeTool_s(doc.Main())
    colors = XCAFDoc_DocumentTool.ColorTool_s(doc.Main())

    def colour(label):
        col = Quantity_Color()
        for mode in (XCAFDoc_ColorSurf, XCAFDoc_ColorGen):
            if colors.GetColor_s(label, mode, col):
                return "#" + "".join(
                    f"{int(round(min(1, max(0, x)) * 255)):02x}"
                    for x in col.Values(Quantity_TOC_sRGB)
                )
        return None

    def leaves(s, k, names, rgb):
        if s.IsNull():
            raise ValueError(f"{k} is unresolved. Locate the missing reference.")
        if s.ShapeType() in (TopAbs_COMPOUND, TopAbs_COMPSOLID):
            it = TopoDS_Iterator(s)
            i = 0
            while it.More():
                i += 1
                yield from leaves(it.Value(), k + f".{i}", names, rgb)
                it.Next()
            if not i:
                warnings.append(f"{k} empty compound, check external components")
            return
        kind = s.ShapeType().name.removeprefix("TopAbs_")
        if s.ShapeType() not in (TopAbs_SOLID, TopAbs_SHELL, TopAbs_FACE):
            warnings.append(f"{k} {kind} has no surface and was omitted")
            return
        valid = BRepCheck_Analyzer(s, True).IsValid()
        bb = Bnd_Box()
        BRepBndLib.AddOptimal_s(s, bb, False, False)
        if bb.IsVoid() or bb.IsOpen():
            raise ValueError(f"{k} invalid bounding box")
        b = np.asarray([bb.CornerMin().Coord(), bb.CornerMax().Coord()])
        if inspect_only:
            yield Part(k, names, kind, None, None, None, b, valid, rgb, list(cylinder_surfaces(s)))
            return
        arrays = surfaces(s, chord, angle, k)
        if arrays is None:
            raise ValueError(f"{k} contains no renderable surface")
        yield Part(k, names, kind, *arrays, b, valid, rgb)

    def walk(item, loc, k, names, inherited):
        if len(names) > 128:
            raise ValueError("Excessive nesting or cyclic CAD references")
        ref = TDF_Label()
        if shapes.GetReferredShape_s(item, ref):
            loc = loc.Multiplied(shapes.GetLocation_s(item))
        else:
            ref = item
        attr = TDataStd_Name()
        text = (
            attr.Get().ToExtString().strip()
            if ref.FindAttribute(TDataStd_Name.GetID_s(), attr)
            else ""
        )
        names = names + [text]
        rgb = colour(item) or colour(ref) or inherited
        children = Sequence_TDF_Label()
        shapes.GetComponents_s(ref, children, False)
        if children.Length():
            for i in range(1, children.Length() + 1):
                yield from walk(children.Value(i), loc, k + f"/{i}", names, rgb)
        else:
            shape = shapes.GetShape_s(ref)
            if shape.IsNull():
                raise ValueError(f"{k} is an unresolved external reference")
            yield from leaves(shape.Moved(loc), k, names, rgb)

    roots = Sequence_TDF_Label()
    shapes.GetFreeShapes(roots)
    for i in range(1, roots.Length() + 1):
        yield from walk(roots.Value(i), TopLoc_Location(), str(i), [], None)


def indexed_mesh(mesh, factor):
    """Keep authored normals. Otherwise split sharp corners without optional SciPy."""
    vertices = np.asarray(mesh.vertices) * factor
    faces = np.asarray(mesh.faces)
    if not len(faces) or faces.min() < 0 or faces.max() >= len(vertices):
        raise ValueError("Mesh has no usable triangle indices")
    # In trimesh 5.2, accessing vertex_normals directly triggers a sparse solve
    # even for a triangle soup. Only use this cache when the importer supplied it.
    authored = mesh._cache["vertex_normals"]
    if authored is not None:
        return vertices, np.asarray(authored), faces
    a, b, c = vertices[faces].transpose(1, 0, 2)
    normals = np.cross(b - a, c - a)
    normals /= np.maximum(np.linalg.norm(normals, axis=1, keepdims=True), 1e-30)
    # Angle-weighted means avoid visible diagonals on a triangulated planar face.
    smooth = np.zeros_like(vertices)
    for i, (p, q, r) in enumerate(((a, b, c), (b, c, a), (c, a, b))):
        u, v = q - p, r - p
        angles = np.arctan2(np.linalg.norm(np.cross(u, v), axis=1), np.sum(u * v, axis=1))
        np.add.at(smooth, faces[:, i], normals * angles[:, None])
    smooth /= np.maximum(np.linalg.norm(smooth, axis=1, keepdims=True), 1e-30)
    hard = np.einsum("ijk,ik->ij", smooth[faces], normals) < np.cos(np.deg2rad(22.5))
    if hard.any():
        old = faces[hard]
        faces = faces.copy()
        faces[hard] = len(vertices) + np.arange(len(old))
        vertices = np.vstack((vertices, vertices[old]))
        smooth = np.vstack((smooth, normals[np.where(hard)[0]]))
    used, remap = np.unique(faces.ravel(), return_inverse=True)
    return vertices[used], smooth[used], remap.reshape(-1, 3)


def mesh_parts(filename, unit, warnings):
    import trimesh

    # Feed bytes, not a filesystem resolver. Ignore OBJ material libraries and textures.
    with filename.open("rb") as src:
        args = (
            {"skip_materials": True, "group_material": False}
            if filename.suffix.lower() == ".obj"
            else {}
        )
        scene = trimesh.load_scene(
            file_obj=src,
            file_type=filename.suffix.lower()[1:],
            process=False,
            resolver=None,
            **args,
        )
    factor = {"m": 1000.0, "mm": 1.0, "cm": 10.0, "in": 25.4}[unit]
    for i, obj in enumerate(scene.graph.nodes_geometry, 1):
        matrix, name = scene.graph[obj]
        mesh = scene.geometry[name].copy()
        if not isinstance(mesh, trimesh.Trimesh):
            raise ValueError("Mesh input must contain triangle surfaces, not only points or lines")
        mesh.apply_transform(matrix)
        # Preserve hard STL edges. Unwelded STL vertices need no topological repairs.
        xyz, normals, faces = indexed_mesh(mesh, factor)
        yield Part(
            str(i), [str(obj)], "MESH", xyz, normals, faces, np.array([xyz.min(0), xyz.max(0)])
        )


def read_parts(filename, unit, up, front, chord, angle, warnings, inspect_only=False):
    ext = filename.suffix.lower()
    if ext in (".step", ".stp", ".iges", ".igs"):
        if unit:
            raise ValueError("CAD units come from the drawing. Do not rescale through --unit.")
        parts = cad_parts(filename, chord, angle, warnings, inspect_only)
    elif ext in (".stl", ".obj", ".ply", ".off"):
        if not unit:
            raise ValueError(
                "Mesh units must be explicit. Use --unit mm, cm, in or m after checking a dimension."
            )
        parts = mesh_parts(filename, unit, warnings)
    else:
        raise ValueError(
            "Use STEP, IGES, STL, OBJ, OFF or PLY. For self-contained GLB use viewer.mjs directly."
        )

    # Signed, proper rotations map the selected source axis to +Z without reflection.
    def direction(a):
        return np.eye(3)["XYZ".index(a[-1])] * (-1 if a.startswith("-") else 1)

    z = direction(up)
    if front:
        x = np.cross(-direction(front), z)
        if not np.any(x):
            raise ValueError("Front and up must be perpendicular.")
    else:
        x = np.array([1, 0, 0]) if not z[0] else np.array([0, 1, 0])
    M = np.stack([x, np.cross(z, x), z])
    for p in parts:
        v = p.bounds @ M.T
        p.bounds = np.stack([v.min(0), v.max(0)])
        if p.cylinders is not None:
            for patch in p.cylinders:
                for field in ("axis", "axis_start_mm", "axis_end_mm"):
                    patch[field] = (patch[field] @ M.T).round(9).tolist()
            if not p.valid:
                warnings.append(f"{p.path} failed CAD validity. Review before use.")
            yield p
            continue
        p.vertices = p.vertices @ M.T
        p.normals = p.normals @ M.T
        if not all(np.isfinite(q).all() for q in (p.vertices, p.normals, p.bounds)):
            raise ValueError(f"{p.path} contains invalid coordinates")
        if p.valid is False:
            warnings.append(f"{p.path} failed CAD validity. Review before use.")
        if p.triangles.size == 0 or p.triangles.min() < 0 or p.triangles.max() >= len(p.vertices):
            raise ValueError(f"{p.path} invalid indices")
        count = len(p.triangles)
        a, b, c = p.vertices[p.triangles].transpose(1, 0, 2)
        keep = np.linalg.norm(np.cross(b - a, c - a), axis=1) > 1e-14
        if not keep.any():
            raise ValueError(f"{p.path} has no nondegenerate triangles")
        if not keep.all():
            valid, indices = np.unique(p.triangles[keep].reshape(-1), return_inverse=True)
            p.vertices, p.normals, p.triangles = (
                p.vertices[valid],
                p.normals[valid],
                indices.reshape(-1, 3),
            )
            warnings.append(
                f"{p.path} skipped {count - len(p.triangles)} degenerate triangles in display mesh"
            )
        sizes = np.linalg.norm(p.normals, axis=1)
        if (sizes < 1e-12).any():
            raise ValueError(f"{p.path} has zero normals. Inspect source faces.")
        p.normals = p.normals / sizes[:, None]
        yield p
