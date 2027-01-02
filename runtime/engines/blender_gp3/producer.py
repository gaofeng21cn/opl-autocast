#!/usr/bin/env python3
"""Blender 5.3 Headless GP3 + Geometry Nodes (`clip_render`) producer with Skia CJK HUD overlay."""
from __future__ import annotations
import json, pathlib as _v4_pl, shutil, sys, tempfile
from pathlib import Path

for _a in _v4_pl.Path(__file__).resolve().parents:
    for _c in (_a / "workbench" / "scripts", _a):
        if (_c / "workbench_core" / "native_exec.py").is_file() and str(_c) not in sys.path:
            sys.path.insert(0, str(_c))
from workbench_core.node_config import get_setting as _v4_cfg_get
from workbench_core.native_exec import run_compat as _v4_run_cmd

BLENDER_SCENE_SCRIPT = r'''
import json, math, os, sys, bpy
from mathutils import Vector

cfg = json.loads(open(sys.argv[sys.argv.index("--") + 1], encoding="utf-8").read())
W, H, FPS, FRAMES = int(cfg["width"]), int(cfg["height"]), int(cfg["fps"]), int(cfg["frames"])
MODE, FRAME_DIR = str((cfg.get("engine_params") or {}).get("mode") or "full"), cfg["frame_dir"]

bpy.ops.wm.read_factory_settings(use_empty=True)
scene = bpy.context.scene
scene.render.engine, scene.render.resolution_x, scene.render.resolution_y, scene.render.resolution_percentage = "BLENDER_EEVEE", W, H, 100
scene.render.fps, scene.frame_start, scene.frame_end = FPS, 1, FRAMES
scene.render.image_settings.file_format, scene.render.filepath, scene.view_settings.view_transform = "PNG", os.path.join(FRAME_DIR, "frame_"), "Standard"
if hasattr(scene, "eevee") and hasattr(scene.eevee, "taa_render_samples"):
    scene.eevee.taa_render_samples = 16

world = bpy.data.worlds.new("NightWorld"); scene.world = world; world.use_nodes = True
if (bg := world.node_tree.nodes.get("Background")):
    bg.inputs[0].default_value, bg.inputs[1].default_value = (0.022, 0.036, 0.088, 1.0), 1.0

def make_mat(name, base_col, roughness=0.55, emit_col=None, emit_str=0.0):
    m = bpy.data.materials.new(name); m.use_nodes = True; b = m.node_tree.nodes.get("Principled BSDF")
    b.inputs["Base Color"].default_value, b.inputs["Roughness"].default_value = (*base_col, 1.0), roughness
    if emit_col and "Emission Color" in b.inputs:
        b.inputs["Emission Color"].default_value, b.inputs["Emission Strength"].default_value = (*emit_col, 1.0), emit_str
    return m

def smooth(obj):
    if obj and obj.type == "MESH" and hasattr(obj.data, "polygons"):
        for p in obj.data.polygons: p.use_smooth = True

def add_obj(op, mat, sm=False, scale=None, **kw):
    op(**kw); o = bpy.context.active_object; o.data.materials.append(mat)
    if scale: o.scale = scale
    if sm: smooth(o)
    return o

m_desk, m_wall, m_phone = make_mat("DeskMat", (0.14, 0.10, 0.085), 0.78), make_mat("NightWall", (0.042, 0.065, 0.145), 0.92), make_mat("PhoneBody", (0.04, 0.05, 0.09), 0.30)
m_screen = make_mat("PhoneScreen", (0.14, 0.42, 0.96), 0.35, (0.16, 0.48, 0.98), 0.95)
m_lamp = make_mat("LampShade", (0.86, 0.56, 0.18), 0.58, (0.94, 0.60, 0.18), 0.65)
m_brass, m_clock, m_face = make_mat("Brass", (0.70, 0.52, 0.26), 0.32), make_mat("ClockRim", (0.76, 0.80, 0.88), 0.38), make_mat("ClockFace", (0.06, 0.09, 0.16), 0.52)
m_tick = make_mat("ClockTick", (0.85, 0.90, 0.98), 0.35, (0.85, 0.90, 0.98), 0.55)
m_pineal = make_mat("PinealOrb", (0.88, 0.52, 0.12), 0.32, (0.94, 0.56, 0.14), 0.82)
m_star = make_mat("Stardust", (0.30, 0.68, 1.0), 0.22, (0.30, 0.68, 1.0), 1.8)

add_obj(bpy.ops.mesh.primitive_cube_add, m_desk, scale=(18.0, 9.0, 0.6), size=1.0, location=(0, 0.2, -0.3))
add_obj(bpy.ops.mesh.primitive_plane_add, m_wall, size=24.0, location=(0, 3.6, 3.8), rotation=(math.pi / 2, 0, 0))
lamp_x, lamp_y = 2.65, 0.25
add_obj(bpy.ops.mesh.primitive_cylinder_add, m_brass, True, radius=0.52, depth=0.14, location=(lamp_x, lamp_y, 0.07))
add_obj(bpy.ops.mesh.primitive_cylinder_add, m_brass, True, radius=0.065, depth=1.55, location=(lamp_x, lamp_y, 0.86))
add_obj(bpy.ops.mesh.primitive_cone_add, m_lamp, True, vertices=48, radius1=0.84, radius2=0.44, depth=1.0, location=(lamp_x, lamp_y, 1.82))

px, py, pz = -2.45, -0.05, 1.22
add_obj(bpy.ops.mesh.primitive_cube_add, m_phone, scale=(0.14, 1.08, 1.92), size=1.0, location=(px, py, pz), rotation=(0.08, 0.24, -0.22))
add_obj(bpy.ops.mesh.primitive_plane_add, m_screen, scale=(1.74, 0.94, 1.0), size=1.0, location=(px + 0.08, py - 0.02, pz + 0.01), rotation=(0.08, math.pi / 2 + 0.24, -0.22))
s_bsdf = m_screen.node_tree.nodes.get("Principled BSDF")
if "Emission Strength" in s_bsdf.inputs:
    for fr, val in ((1, 1.05), (max(2, int(FRAMES * 0.55)), 0.95 if MODE != "outro_shot" else 0.45), (FRAMES, 0.40)):
        s_bsdf.inputs["Emission Strength"].default_value = val
        s_bsdf.inputs["Emission Strength"].keyframe_insert(data_path="default_value", frame=fr)

cx, cy, cz = 0.15, 1.65, 2.22
add_obj(bpy.ops.mesh.primitive_torus_add, m_clock, True, major_radius=1.08, minor_radius=0.095, major_segments=64, minor_segments=20, location=(cx, cy, cz), rotation=(math.pi / 2, 0, 0))
add_obj(bpy.ops.mesh.primitive_cylinder_add, m_face, True, vertices=64, radius=1.02, depth=0.10, location=(cx, cy + 0.04, cz), rotation=(math.pi / 2, 0, 0))
for i in range(12):
    a = (i / 12.0) * math.pi * 2.0
    add_obj(bpy.ops.mesh.primitive_uv_sphere_add, m_tick, segments=12, ring_count=8, radius=0.052 if i % 3 == 0 else 0.032, location=(cx + math.sin(a) * 0.84, cy - 0.025, cz + math.cos(a) * 0.84))
add_obj(bpy.ops.mesh.primitive_uv_sphere_add, m_lamp, True, segments=16, ring_count=10, radius=0.07, location=(cx, cy - 0.07, cz))

for name, dy, sc, dz, r0, r1, mat in (("HrPivot", -0.045, (0.065, 0.035, 0.50), 0.22, 0.42, 0.72, m_clock), ("MinPivot", -0.06, (0.042, 0.032, 0.74), 0.34, -0.5, 2.2, m_lamp)):
    hand = add_obj(bpy.ops.mesh.primitive_cube_add, mat, scale=sc, size=1.0, location=(cx, cy + dy, cz))
    piv = bpy.data.objects.new(name, None); piv.location = (cx, cy + dy, cz); bpy.context.collection.objects.link(piv)
    hand.parent = piv; hand.location = (0, 0, dz)
    for fr, ry in ((1, r0), (FRAMES, r1)):
        piv.rotation_euler = (0, ry, 0); piv.keyframe_insert(data_path="rotation_euler", frame=fr)

orb = add_obj(bpy.ops.mesh.primitive_ico_sphere_add, m_pineal, True, subdivisions=4, radius=0.38, location=(0.82, -0.35, 0.72))
for fr, z in ((1, 0.68), (max(2, int(FRAMES * 0.5)), 0.86), (FRAMES, 0.70)):
    orb.location.z = z; orb.keyframe_insert(data_path="location", frame=fr)

cd = bpy.data.curves.new("BlueWaveCurve", type="CURVE"); cd.dimensions = "3D"; sp = cd.splines.new("POLY"); sp.points.add(47)
for i in range(48):
    u = i / 47.0
    sp.points[i].co = (-1.95 + u * 2.08, -0.15 + math.sin(u * math.pi * 4.0) * 0.24, 1.24 + u * 0.14 + math.cos(u * math.pi * 4.0) * 0.22, 1.0)
cobj = bpy.data.objects.new("BlueWave", cd); bpy.context.collection.objects.link(cobj)
gn = bpy.data.node_groups.new("WaveGN", "GeometryNodeTree"); cobj.modifiers.new("WaveParticles", "NODES").node_group = gn
gn.interface.new_socket(name="Geometry", in_out="INPUT", socket_type="NodeSocketGeometry")
gn.interface.new_socket(name="Geometry", in_out="OUTPUT", socket_type="NodeSocketGeometry")
n_in, n_out = gn.nodes.new("NodeGroupInput"), gn.nodes.new("NodeGroupOutput")
n_res, n_ico, n_inst, n_mat = gn.nodes.new("GeometryNodeResampleCurve"), gn.nodes.new("GeometryNodeMeshIcoSphere"), gn.nodes.new("GeometryNodeInstanceOnPoints"), gn.nodes.new("GeometryNodeSetMaterial")
n_res.inputs["Count"].default_value, n_ico.inputs["Radius"].default_value, n_ico.inputs["Subdivisions"].default_value, n_mat.inputs["Material"].default_value = 30, 0.055, 2, m_star
for a, b in ((n_in.outputs["Geometry"], n_res.inputs["Curve"]), (n_res.outputs["Curve"], n_inst.inputs["Points"]), (n_ico.outputs["Mesh"], n_inst.inputs["Instance"]), (n_inst.outputs["Instances"], n_mat.inputs["Geometry"]), (n_mat.outputs["Geometry"], n_out.inputs["Geometry"])):
    gn.links.new(a, b)

gpd = bpy.data.grease_pencils.new("StorybookGP3"); bpy.context.collection.objects.link(bpy.data.objects.new("StorybookGP3", gpd))
for nm, col in (("GPInkBlue", (0.38, 0.72, 1.0, 1.0)), ("GPInkWarm", (0.98, 0.76, 0.28, 1.0))):
    gm = bpy.data.materials.new(nm); bpy.data.materials.create_gpencil_data(gm); gm.grease_pencil.color = col; gpd.materials.append(gm)
gpl = gpd.layers.new("HandDrawnArcs")
for fi in range(1, FRAMES + 1, max(1, FRAMES // 24)):
    d = gpl.frames.new(fi).drawing; d.add_strokes([36, 48]); ph = (fi / float(FRAMES)) * math.pi * 2.0
    s0, s1 = d.strokes[0], d.strokes[1]; s0.material_index, s1.material_index, s1.cyclic = 0, 1, True
    for k, pt in enumerate(s0.points):
        u = k / 35.0; pt.position, pt.radius = Vector((-2.02 + u * 2.40, -0.35 + math.sin(u * 5.0 + ph) * 0.14, 0.78 + math.sin(u * math.pi) * 0.34)), 0.020 + 0.008 * math.sin(u * math.pi)
    for k, pt in enumerate(s1.points):
        a = (k / 48.0) * math.pi * 2.0 + ph * 0.45; rad = 0.96 + 0.05 * math.sin(ph * 2.0 + a * 3.0)
        pt.position, pt.radius = Vector((lamp_x + math.cos(a) * rad, lamp_y - 0.15, 1.80 + math.sin(a) * rad * 0.88)), 0.018

for lt, loc, rot, col, en, sz in (("POINT", (lamp_x, -0.35, 1.50), None, (1.0, 0.72, 0.34), 110.0, None), ("AREA", (-1.95, -0.35, 1.25), (0, -math.pi / 2 + 0.25, -0.2), (0.28, 0.58, 1.0), 120.0, 1.8), ("SUN", (0, -5, 6), (0.9, 0.08, 0.15), (0.72, 0.82, 1.0), 0.75, None)):
    bpy.ops.object.light_add(type=lt, location=loc, **({"rotation": rot} if rot else {}))
    ld = bpy.context.active_object.data; ld.color, ld.energy = col, en
    if sz: ld.size = sz

bpy.ops.object.camera_add(location=(0.0, -11.4, 2.55), rotation=(1.46, 0, 0))
cam = bpy.context.active_object; cam.data.lens, cam.data.dof.use_dof, cam.data.dof.focus_distance, cam.data.dof.aperture_fstop = 35, True, 11.4, 5.6
scene.camera = cam
for fr, loc, rot in ((1, (-0.72, -11.9, 2.68), (1.46, 0, -0.065)), (FRAMES, (0.58, -10.4, 2.38), (1.47, 0, 0.055))):
    cam.location, cam.rotation_euler = loc, rot
    cam.keyframe_insert(data_path="location", frame=fr); cam.keyframe_insert(data_path="rotation_euler", frame=fr)
bpy.ops.render.render(animation=True)
'''

HUD_NODE_SCRIPT = r'''
const fs = require('node:fs'), path = require('node:path'), { createRequire } = require('node:module');
const [wbDir, outPng, W, H, mode] = [process.argv[2], process.argv[3], Number(process.argv[4]), Number(process.argv[5]), process.argv[6]];
const { Canvas } = createRequire(path.join(wbDir, 'package.json'))('skia-canvas');
const canvas = new Canvas(W, H), ctx = canvas.getContext('2d'), FONT = '"PingFang SC", "Hiragino Sans GB", "Heiti SC", sans-serif';
const topG = ctx.createLinearGradient(0, 0, 0, 150); topG.addColorStop(0, 'rgba(6,10,22,0.72)'); topG.addColorStop(1, 'rgba(6,10,22,0)'); ctx.fillStyle = topG; ctx.fillRect(0, 0, W, 150);
const botG = ctx.createLinearGradient(0, H - 90, 0, H); botG.addColorStop(0, 'rgba(6,10,22,0)'); botG.addColorStop(1, 'rgba(6,10,22,0.65)'); ctx.fillStyle = botG; ctx.fillRect(0, H - 90, W, 90);
ctx.font = `700 15px ${FONT}`; ctx.fillStyle = '#93C5FD'; ctx.fillText('BLENDER 5.3 GP3  ·  GEOMETRY NODES + GREASE PENCIL 3 + EEVEE 景深', 52, 46);
ctx.font = `900 34px ${FONT}`; ctx.fillStyle = '#F8FAFC'; ctx.fillText(mode === 'outro_shot' ? '关掉蓝光、留一盏暖灯 · 迎接深度睡眠' : '暖黄台灯与冷蓝屏幕的双光源博弈 · 手绘光弧景箱', 52, 92);
ctx.font = `600 14px ${FONT}`; ctx.fillStyle = 'rgba(147,197,253,0.90)'; ctx.fillText('◀ 冷蓝屏幕光 (460–480nm)', 52, H - 52);
ctx.textAlign = 'right'; ctx.fillStyle = 'rgba(252,211,77,0.92)'; ctx.fillText('松果体信号球 · 暖黄台灯 (<2700K) + GP3 手绘光环 ▶', W - 52, H - 52);
ctx.textAlign = 'left'; ctx.font = `600 13px ${FONT}`; ctx.fillStyle = 'rgba(203,213,225,0.72)'; ctx.fillText('OPL AutoCast Plugin #6 · blender_gp3 · 2.5D 绘本景箱 · 1280×720@24fps', 52, H - 22);
fs.writeFileSync(outPng, canvas.toBufferSync('png'));
'''


def find_blender() -> str:
    env_b = _v4_cfg_get("blender_bin", "").strip()
    if env_b and Path(env_b).is_file():
        return env_b
    mac = Path("/Applications/Blender.app/Contents/MacOS/Blender")
    return str(mac) if mac.is_file() else (shutil.which("blender") or "blender")


def main() -> None:
    cfg = json.loads(Path(sys.argv[1]).read_text(encoding="utf-8"))
    w, h, fps, frames = int(cfg.get("width", 1280)), int(cfg.get("height", 720)), int(cfg.get("fps", 24)), int(cfg.get("frames", 24))
    clip_out, wb_dir = Path(cfg["clip_out"]).resolve(), Path(cfg.get("workbench_dir") or Path(__file__).resolve().parents[2] / "workbench")
    params = cfg.get("engine_params") or {}
    work = Path(tempfile.mkdtemp(prefix="opl_gp3_"))
    try:
        frame_dir = work / "frames"; frame_dir.mkdir(parents=True, exist_ok=True)
        job_cfg, scene_py, hud_png, hud_js = work / "job.json", work / "render_scene.py", work / "hud.png", work / "make_hud.cjs"
        job_cfg.write_text(json.dumps({"width": w, "height": h, "fps": fps, "frames": frames, "frame_dir": str(frame_dir), "engine_params": params}), encoding="utf-8")
        scene_py.write_text(BLENDER_SCENE_SCRIPT, encoding="utf-8")
        hud_js.write_text(HUD_NODE_SCRIPT, encoding="utf-8")
        _v4_run_cmd([find_blender(), "--background", "--python-exit-code", "1", "--python", str(scene_py), "--", str(job_cfg)], check=True, stdout=sys.stderr, stderr=sys.stderr)
        _v4_run_cmd([shutil.which("node") or "/opt/homebrew/bin/node", str(hud_js), str(wb_dir), str(hud_png), str(w), str(h), str(params.get("mode") or "full")], check=True, stdout=sys.stderr, stderr=sys.stderr)
        clip_out.parent.mkdir(parents=True, exist_ok=True)
        _v4_run_cmd(["ffmpeg", "-v", "error", "-y", "-framerate", str(fps), "-i", str(frame_dir / "frame_%04d.png"), "-i", str(hud_png), "-filter_complex", "[0:v][1:v]overlay=0:0:format=auto", "-c:v", "libx264", "-preset", "fast", "-crf", "18", "-pix_fmt", "yuv420p", str(clip_out)], check=True, stdout=sys.stderr, stderr=sys.stderr)
    finally:
        shutil.rmtree(work, ignore_errors=True)


if __name__ == "__main__":
    main()
