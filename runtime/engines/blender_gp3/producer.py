#!/usr/bin/env python3
"""Blender 5.3 Headless GP3 + Geometry Nodes (`clip_render`) producer with Skia CJK HUD overlay."""

from __future__ import annotations
import pathlib as _v4_pl, sys as _v4_sys
for _a in _v4_pl.Path(__file__).resolve().parents:
    for _c in (_a / 'workbench' / 'scripts', _a):
        if (_c / 'workbench_core' / 'native_exec.py').is_file() and str(_c) not in _v4_sys.path:
            _v4_sys.path.insert(0, str(_c))
from workbench_core.node_config import get_setting as _v4_cfg_get, has_setting as _v4_cfg_has
from workbench_core.native_exec import run_compat as _v4_run_cmd, check_output_compat as _v4_chk_out, NativeCommandError as _v4_cmd_err, NativeTimeoutError as _v4_timeout_err, PIPE_SENTINEL as _V4_PIPE, DEVNULL_SENTINEL as _V4_DEVNULL, STDOUT_SENTINEL as _V4_STDOUT

import json
import os
import shutil
import sys
import tempfile
from pathlib import Path

BLENDER_SCENE_SCRIPT = r'''
import json, math, os, sys
import bpy
from mathutils import Vector

argv = sys.argv
cfg_path = argv[argv.index("--") + 1]
cfg = json.loads(open(cfg_path, "r", encoding="utf-8").read())

W = int(cfg["width"])
H = int(cfg["height"])
FPS = int(cfg["fps"])
FRAMES = int(cfg["frames"])
MODE = str((cfg.get("engine_params") or {}).get("mode") or "full")
FRAME_DIR = cfg["frame_dir"]

bpy.ops.wm.read_factory_settings(use_empty=True)
scene = bpy.context.scene
scene.render.engine = "BLENDER_EEVEE"
scene.render.resolution_x = W
scene.render.resolution_y = H
scene.render.resolution_percentage = 100
scene.render.fps = FPS
scene.frame_start = 1
scene.frame_end = FRAMES
scene.render.image_settings.file_format = "PNG"
scene.render.filepath = os.path.join(FRAME_DIR, "frame_")
scene.view_settings.view_transform = "Standard"

if hasattr(scene, "eevee") and hasattr(scene.eevee, "taa_render_samples"):
    scene.eevee.taa_render_samples = 16

# Rich twilight indigo backdrop
world = bpy.data.worlds.new("NightWorld")
scene.world = world
world.use_nodes = True
bg = world.node_tree.nodes.get("Background")
if bg:
    bg.inputs[0].default_value = (0.022, 0.036, 0.088, 1.0)
    bg.inputs[1].default_value = 1.0

def make_mat(name, base_col, roughness=0.55, emit_col=None, emit_str=0.0):
    m = bpy.data.materials.new(name)
    m.use_nodes = True
    bsdf = m.node_tree.nodes.get("Principled BSDF")
    bsdf.inputs["Base Color"].default_value = (*base_col, 1.0)
    bsdf.inputs["Roughness"].default_value = roughness
    if emit_col and "Emission Color" in bsdf.inputs:
        bsdf.inputs["Emission Color"].default_value = (*emit_col, 1.0)
        bsdf.inputs["Emission Strength"].default_value = emit_str
    return m

def shade_smooth(obj):
    if obj and obj.type == "MESH" and hasattr(obj.data, "polygons"):
        for poly in obj.data.polygons:
            poly.use_smooth = True

mat_desk = make_mat("DeskMat", (0.14, 0.10, 0.085), 0.78)
mat_wall = make_mat("NightWall", (0.042, 0.065, 0.145), 0.92)
mat_phone = make_mat("PhoneBody", (0.04, 0.05, 0.09), 0.30)
# Controlled emission so screen, lampshade & orb retain rich 3D shading (zero blown highlights!)
mat_screen = make_mat("PhoneScreen", (0.14, 0.42, 0.96), 0.35, (0.16, 0.48, 0.98), 0.95)
mat_lamp = make_mat("LampShade", (0.86, 0.56, 0.18), 0.58, (0.94, 0.60, 0.18), 0.65)
mat_brass = make_mat("Brass", (0.70, 0.52, 0.26), 0.32)
mat_clock = make_mat("ClockRim", (0.76, 0.80, 0.88), 0.38)
mat_face = make_mat("ClockFace", (0.06, 0.09, 0.16), 0.52)
mat_tick = make_mat("ClockTick", (0.85, 0.90, 0.98), 0.35, (0.85, 0.90, 0.98), 0.55)
mat_pineal = make_mat("PinealOrb", (0.88, 0.52, 0.12), 0.32, (0.94, 0.56, 0.14), 0.82)
mat_stardust = make_mat("Stardust", (0.30, 0.68, 1.0), 0.22, (0.30, 0.68, 1.0), 1.8)

# Diorama tabletop stage
bpy.ops.mesh.primitive_cube_add(size=1.0, location=(0, 0.2, -0.3))
desk = bpy.context.active_object
desk.scale = (18.0, 9.0, 0.6)
desk.data.materials.append(mat_desk)

# Backdrop wall
bpy.ops.mesh.primitive_plane_add(size=24.0, location=(0, 3.6, 3.8), rotation=(math.pi / 2, 0, 0))
wall = bpy.context.active_object
wall.data.materials.append(mat_wall)

# Bedside warm paper lamp (right, framed comfortably inside safe margins)
lamp_x, lamp_y = 2.65, 0.25
bpy.ops.mesh.primitive_cylinder_add(radius=0.52, depth=0.14, location=(lamp_x, lamp_y, 0.07))
base = bpy.context.active_object
base.data.materials.append(mat_brass)
shade_smooth(base)
bpy.ops.mesh.primitive_cylinder_add(radius=0.065, depth=1.55, location=(lamp_x, lamp_y, 0.86))
stem = bpy.context.active_object
stem.data.materials.append(mat_brass)
shade_smooth(stem)
bpy.ops.mesh.primitive_cone_add(vertices=48, radius1=0.84, radius2=0.44, depth=1.0, location=(lamp_x, lamp_y, 1.82))
shade = bpy.context.active_object
shade.data.materials.append(mat_lamp)
shade_smooth(shade)

# Smartphone slab (left, framed comfortably inside safe margins)
phone_x, phone_y, phone_z = -2.45, -0.05, 1.22
bpy.ops.mesh.primitive_cube_add(size=1.0, location=(phone_x, phone_y, phone_z), rotation=(0.08, 0.24, -0.22))
phone = bpy.context.active_object
phone.scale = (0.14, 1.08, 1.92)
phone.data.materials.append(mat_phone)

bpy.ops.mesh.primitive_plane_add(size=1.0, location=(phone_x + 0.08, phone_y - 0.02, phone_z + 0.01), rotation=(0.08, math.pi / 2 + 0.24, -0.22))
screen = bpy.context.active_object
screen.scale = (1.74, 0.94, 1.0)
screen.data.materials.append(mat_screen)

# Animate phone emission dimming softly in second half
screen_bsdf = mat_screen.node_tree.nodes.get("Principled BSDF")
if "Emission Strength" in screen_bsdf.inputs:
    screen_bsdf.inputs["Emission Strength"].default_value = 1.05
    screen_bsdf.inputs["Emission Strength"].keyframe_insert(data_path="default_value", frame=1)
    screen_bsdf.inputs["Emission Strength"].default_value = 0.95 if MODE != "outro_shot" else 0.45
    screen_bsdf.inputs["Emission Strength"].keyframe_insert(data_path="default_value", frame=max(2, int(FRAMES * 0.55)))
    screen_bsdf.inputs["Emission Strength"].default_value = 0.40
    screen_bsdf.inputs["Emission Strength"].keyframe_insert(data_path="default_value", frame=FRAMES)

# Stylized circadian clock with 12 tick dots, hub pin, and hour + minute hands
clk_x, clk_y, clk_z = 0.15, 1.65, 2.22
bpy.ops.mesh.primitive_torus_add(major_radius=1.08, minor_radius=0.095, major_segments=64, minor_segments=20, location=(clk_x, clk_y, clk_z), rotation=(math.pi / 2, 0, 0))
rim = bpy.context.active_object
rim.data.materials.append(mat_clock)
shade_smooth(rim)
bpy.ops.mesh.primitive_cylinder_add(vertices=64, radius=1.02, depth=0.10, location=(clk_x, clk_y + 0.04, clk_z), rotation=(math.pi / 2, 0, 0))
cface = bpy.context.active_object
cface.data.materials.append(mat_face)
shade_smooth(cface)

for i in range(12):
    ang = (i / 12.0) * math.pi * 2.0
    tx = clk_x + math.sin(ang) * 0.84
    tz = clk_z + math.cos(ang) * 0.84
    rad = 0.052 if i % 3 == 0 else 0.032
    bpy.ops.mesh.primitive_uv_sphere_add(segments=12, ring_count=8, radius=rad, location=(tx, clk_y - 0.025, tz))
    tk = bpy.context.active_object
    tk.data.materials.append(mat_tick)

# Center pin
bpy.ops.mesh.primitive_uv_sphere_add(segments=16, ring_count=10, radius=0.07, location=(clk_x, clk_y - 0.07, clk_z))
hub = bpy.context.active_object
hub.data.materials.append(mat_lamp)
shade_smooth(hub)

# Hour hand (shorter, thicker, pinned at hub)
bpy.ops.mesh.primitive_cube_add(size=1.0, location=(clk_x, clk_y - 0.045, clk_z))
hr_hand = bpy.context.active_object
hr_hand.scale = (0.065, 0.035, 0.50)
hr_hand.data.materials.append(mat_clock)
hr_pivot = bpy.data.objects.new("HrPivot", None)
hr_pivot.location = (clk_x, clk_y - 0.045, clk_z)
bpy.context.collection.objects.link(hr_pivot)
hr_hand.parent = hr_pivot
hr_hand.location = (0, 0, 0.22)
hr_pivot.rotation_euler = (0, 0.42, 0)
hr_pivot.keyframe_insert(data_path="rotation_euler", frame=1)
hr_pivot.rotation_euler = (0, 0.72, 0)
hr_pivot.keyframe_insert(data_path="rotation_euler", frame=FRAMES)

# Minute hand (longer, warm gold)
bpy.ops.mesh.primitive_cube_add(size=1.0, location=(clk_x, clk_y - 0.06, clk_z))
min_hand = bpy.context.active_object
min_hand.scale = (0.042, 0.032, 0.74)
min_hand.data.materials.append(mat_lamp)
min_pivot = bpy.data.objects.new("MinPivot", None)
min_pivot.location = (clk_x, clk_y - 0.06, clk_z)
bpy.context.collection.objects.link(min_pivot)
min_hand.parent = min_pivot
min_hand.location = (0, 0, 0.34)
min_pivot.rotation_euler = (0, -0.5, 0)
min_pivot.keyframe_insert(data_path="rotation_euler", frame=1)
min_pivot.rotation_euler = (0, 2.2, 0)
min_pivot.keyframe_insert(data_path="rotation_euler", frame=FRAMES)

# Smooth high-subdivision glowing pineal / sleep orb tucked LOWER so clock dial stays 100% unobstructed
bpy.ops.mesh.primitive_ico_sphere_add(subdivisions=4, radius=0.38, location=(0.82, -0.35, 0.72))
orb = bpy.context.active_object
orb.data.materials.append(mat_pineal)
shade_smooth(orb)
orb.location.z = 0.68
orb.keyframe_insert(data_path="location", frame=1)
orb.location.z = 0.86
orb.keyframe_insert(data_path="location", frame=max(2, int(FRAMES * 0.5)))
orb.location.z = 0.70
orb.keyframe_insert(data_path="location", frame=FRAMES)

# Geometry Nodes spiral photon particles traveling cleanly from screen front to orb (no interpenetration!)
curve_data = bpy.data.curves.new("BlueWaveCurve", type="CURVE")
curve_data.dimensions = "3D"
spline = curve_data.splines.new("POLY")
n_pts = 48
spline.points.add(n_pts - 1)
for i in range(n_pts):
    u = i / (n_pts - 1)
    x = -1.95 + u * 2.08
    y = -0.15 + math.sin(u * math.pi * 4.0) * 0.24
    z = 1.24 + u * 0.14 + math.cos(u * math.pi * 4.0) * 0.22
    spline.points[i].co = (x, y, z, 1.0)
curve_obj = bpy.data.objects.new("BlueWave", curve_data)
bpy.context.collection.objects.link(curve_obj)

gn_mod = curve_obj.modifiers.new("WaveParticles", "NODES")
gn_tree = bpy.data.node_groups.new("WaveGN", "GeometryNodeTree")
gn_mod.node_group = gn_tree
gn_tree.interface.new_socket(name="Geometry", in_out="INPUT", socket_type="NodeSocketGeometry")
gn_tree.interface.new_socket(name="Geometry", in_out="OUTPUT", socket_type="NodeSocketGeometry")
nodes = gn_tree.nodes
links = gn_tree.links
n_in = nodes.new("NodeGroupInput")
n_out = nodes.new("NodeGroupOutput")
n_resamp = nodes.new("GeometryNodeResampleCurve")
n_resamp.inputs["Count"].default_value = 30
n_ico = nodes.new("GeometryNodeMeshIcoSphere")
n_ico.inputs["Radius"].default_value = 0.055
n_ico.inputs["Subdivisions"].default_value = 2
n_inst = nodes.new("GeometryNodeInstanceOnPoints")
n_set_mat = nodes.new("GeometryNodeSetMaterial")
n_set_mat.inputs["Material"].default_value = mat_stardust
links.new(n_in.outputs["Geometry"], n_resamp.inputs["Curve"])
links.new(n_resamp.outputs["Curve"], n_inst.inputs["Points"])
links.new(n_ico.outputs["Mesh"], n_inst.inputs["Instance"])
links.new(n_inst.outputs["Instances"], n_set_mat.inputs["Geometry"])
links.new(n_set_mat.outputs["Geometry"], n_out.inputs["Geometry"])

# Grease Pencil 3 smooth hand-drawn arcs cleanly positioned around lamp halo & wave crest
gp_data = bpy.data.grease_pencils.new("StorybookGP3")
gp_obj = bpy.data.objects.new("StorybookGP3", gp_data)
bpy.context.collection.objects.link(gp_obj)
gp_mat_blue = bpy.data.materials.new("GPInkBlue")
bpy.data.materials.create_gpencil_data(gp_mat_blue)
gp_mat_blue.grease_pencil.color = (0.38, 0.72, 1.0, 1.0)
gp_data.materials.append(gp_mat_blue)

gp_mat_warm = bpy.data.materials.new("GPInkWarm")
bpy.data.materials.create_gpencil_data(gp_mat_warm)
gp_mat_warm.grease_pencil.color = (0.98, 0.76, 0.28, 1.0)
gp_data.materials.append(gp_mat_warm)

gp_layer = gp_data.layers.new("HandDrawnArcs")
step_f = max(1, FRAMES // 24)
for fi in range(1, FRAMES + 1, step_f):
    fr = gp_layer.frames.new(fi)
    d = fr.drawing
    d.add_strokes([36, 48])
    phase = (fi / float(FRAMES)) * math.pi * 2.0
    # Smooth arc floating low between phone and orb (never crosses clock dial!)
    s0 = d.strokes[0]
    s0.material_index = 0
    for k, pt in enumerate(s0.points):
        u = k / 35.0
        pt.position = Vector((-2.02 + u * 2.40, -0.35 + math.sin(u * 5.0 + phase) * 0.14, 0.78 + math.sin(u * math.pi) * 0.34))
        pt.radius = 0.020 + 0.008 * math.sin(u * math.pi)
    # Smooth cyclic warm halo hugging the lampshade
    s1 = d.strokes[1]
    s1.material_index = 1
    s1.cyclic = True
    for k, pt in enumerate(s1.points):
        a = (k / 48.0) * math.pi * 2.0 + phase * 0.45
        rad = 0.96 + 0.05 * math.sin(phase * 2.0 + a * 3.0)
        pt.position = Vector((lamp_x + math.cos(a) * rad, lamp_y - 0.15, 1.80 + math.sin(a) * rad * 0.88))
        pt.radius = 0.018

# Balanced warm + cool diorama lighting
bpy.ops.object.light_add(type="POINT", location=(lamp_x, -0.35, 1.50))
warm_l = bpy.context.active_object
warm_l.data.color = (1.0, 0.72, 0.34)
warm_l.data.energy = 110.0

bpy.ops.object.light_add(type="AREA", location=(-1.95, -0.35, 1.25), rotation=(0, -math.pi / 2 + 0.25, -0.2))
blue_l = bpy.context.active_object
blue_l.data.color = (0.28, 0.58, 1.0)
blue_l.data.energy = 120.0
blue_l.data.size = 1.8

bpy.ops.object.light_add(type="SUN", location=(0, -5, 6), rotation=(0.9, 0.08, 0.15))
rim_s = bpy.context.active_object
rim_s.data.color = (0.72, 0.82, 1.0)
rim_s.data.energy = 0.75

# Wider framed camera with generous safe margin so ZERO clipping occurs on any frame!
bpy.ops.object.camera_add(location=(0.0, -11.4, 2.55), rotation=(1.46, 0, 0))
cam = bpy.context.active_object
cam.data.lens = 35
cam.data.dof.use_dof = True
cam.data.dof.focus_distance = 11.4
cam.data.dof.aperture_fstop = 5.6
scene.camera = cam

cam.location = (-0.72, -11.9, 2.68)
cam.rotation_euler = (1.46, 0, -0.065)
cam.keyframe_insert(data_path="location", frame=1)
cam.keyframe_insert(data_path="rotation_euler", frame=1)

cam.location = (0.58, -10.4, 2.38)
cam.rotation_euler = (1.47, 0, 0.055)
cam.keyframe_insert(data_path="location", frame=FRAMES)
cam.keyframe_insert(data_path="rotation_euler", frame=FRAMES)

bpy.ops.render.render(animation=True)
'''

HUD_NODE_SCRIPT = r'''
const fs = require('node:fs');
const path = require('node:path');
const { createRequire } = require('node:module');
const wbDir = process.argv[2];
const outPng = process.argv[3];
const W = Number(process.argv[4]);
const H = Number(process.argv[5]);
const mode = process.argv[6];
const req = createRequire(path.join(wbDir, 'package.json'));
const { Canvas } = req('skia-canvas');
const canvas = new Canvas(W, H);
const ctx = canvas.getContext('2d');
const FONT = '"PingFang SC", "Hiragino Sans GB", "Heiti SC", sans-serif';

// Subtle top & bottom gradient scrims for crisp readable CJK typography
const topG = ctx.createLinearGradient(0, 0, 0, 150);
topG.addColorStop(0, 'rgba(6, 10, 22, 0.72)');
topG.addColorStop(1, 'rgba(6, 10, 22, 0)');
ctx.fillStyle = topG;
ctx.fillRect(0, 0, W, 150);

const botG = ctx.createLinearGradient(0, H - 90, 0, H);
botG.addColorStop(0, 'rgba(6, 10, 22, 0)');
botG.addColorStop(1, 'rgba(6, 10, 22, 0.65)');
ctx.fillStyle = botG;
ctx.fillRect(0, H - 90, W, 90);

ctx.font = `700 15px ${FONT}`;
ctx.fillStyle = '#93C5FD';
ctx.fillText('BLENDER 5.3 GP3  ·  GEOMETRY NODES + GREASE PENCIL 3 + EEVEE 景深', 52, 46);

ctx.font = `900 34px ${FONT}`;
ctx.fillStyle = '#F8FAFC';
const title = mode === 'outro_shot'
  ? '关掉蓝光、留一盏暖灯 · 迎接深度睡眠'
  : '暖黄台灯与冷蓝屏幕的双光源博弈 · 手绘光弧景箱';
ctx.fillText(title, 52, 92);

// Small tasteful labels near left/right bottom (never blocking center diorama)
ctx.font = `600 14px ${FONT}`;
ctx.fillStyle = 'rgba(147, 197, 253, 0.90)';
ctx.fillText('◀ 冷蓝屏幕光 (460–480nm)', 52, H - 52);
ctx.textAlign = 'right';
ctx.fillStyle = 'rgba(252, 211, 77, 0.92)';
ctx.fillText('松果体信号球 · 暖黄台灯 (<2700K) + GP3 手绘光环 ▶', W - 52, H - 52);

ctx.textAlign = 'left';
ctx.font = `600 13px ${FONT}`;
ctx.fillStyle = 'rgba(203, 213, 225, 0.72)';
ctx.fillText('OPL AutoCast Plugin #6 · blender_gp3 · 2.5D 绘本景箱 · 1280×720@24fps', 52, H - 22);

fs.writeFileSync(outPng, canvas.toBufferSync('png'));
'''


def find_blender() -> str:
    env_b = _v4_cfg_get('blender_bin', "").strip()
    if env_b and Path(env_b).is_file():
        return env_b
    mac = Path("/Applications/Blender.app/Contents/MacOS/Blender")
    if mac.is_file():
        return str(mac)
    return shutil.which("blender") or "blender"


def main() -> None:
    cfg = json.loads(Path(sys.argv[1]).read_text(encoding="utf-8"))
    width = int(cfg.get("width", 1280))
    height = int(cfg.get("height", 720))
    fps = int(cfg.get("fps", 24))
    frames = int(cfg.get("frames", 24))
    clip_out = Path(cfg["clip_out"]).resolve()
    wb_dir = Path(cfg.get("workbench_dir") or Path(__file__).resolve().parents[2] / "workbench")
    params = cfg.get("engine_params") or {}
    mode = str(params.get("mode") or "full")

    work = Path(tempfile.mkdtemp(prefix="opl_gp3_"))
    try:
        frame_dir = work / "frames"
        frame_dir.mkdir(parents=True, exist_ok=True)
        job_cfg = work / "job.json"
        job_cfg.write_text(
            json.dumps({
                "width": width,
                "height": height,
                "fps": fps,
                "frames": frames,
                "frame_dir": str(frame_dir),
                "engine_params": params,
            }),
            encoding="utf-8",
        )
        scene_py = work / "render_scene.py"
        scene_py.write_text(BLENDER_SCENE_SCRIPT, encoding="utf-8")

        (lambda *a, **kw: _v4_run_cmd(*a, check=True, **kw).returncode)(
            [find_blender(), "--background", "--python-exit-code", "1", "--python", str(scene_py), "--", str(job_cfg)],
            stdout=sys.stderr,
            stderr=sys.stderr,
        )

        # Render crisp transparent CJK HUD PNG via Skia (works even when FFmpeg lacks libfreetype/drawtext)
        hud_png = work / "hud.png"
        hud_js = work / "make_hud.cjs"
        hud_js.write_text(HUD_NODE_SCRIPT, encoding="utf-8")
        node_bin = shutil.which("node") or "/opt/homebrew/bin/node"
        (lambda *a, **kw: _v4_run_cmd(*a, check=True, **kw).returncode)(
            [node_bin, str(hud_js), str(wb_dir), str(hud_png), str(width), str(height), mode],
            stdout=sys.stderr,
            stderr=sys.stderr,
        )

        clip_out.parent.mkdir(parents=True, exist_ok=True)
        ff = [
            "ffmpeg",
            "-v",
            "error",
            "-y",
            "-framerate",
            str(fps),
            "-i",
            str(frame_dir / "frame_%04d.png"),
            "-i",
            str(hud_png),
            "-filter_complex",
            "[0:v][1:v]overlay=0:0:format=auto",
            "-c:v",
            "libx264",
            "-preset",
            "fast",
            "-crf",
            "18",
            "-pix_fmt",
            "yuv420p",
            str(clip_out),
        ]
        (lambda *a, **kw: _v4_run_cmd(*a, check=True, **kw).returncode)(ff, stdout=sys.stderr, stderr=sys.stderr)
    finally:
        shutil.rmtree(work, ignore_errors=True)


if __name__ == "__main__":
    main()
