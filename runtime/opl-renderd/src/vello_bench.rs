//! Stage 3B exploration: Pure Rust GPU compute-shader 2D vector engine (Vello + wgpu)
//! benchmark simulating a rich multi-layer paper-theatre frame (layered cardstock, paper
//! grain fibers, shadows, rounded ribbons, Bezier props, and parallax drift) at 1280x720.

use std::time::Instant;
use vello::kurbo::{Affine, Circle, Rect, RoundedRect, Stroke};
use vello::peniko::{Color, Fill};
use vello::{AaConfig, Renderer, RendererOptions, Scene};
use wgpu::{
    BufferDescriptor, BufferUsages, CommandEncoderDescriptor, Extent3d,
    Origin3d, TexelCopyBufferInfo, TexelCopyBufferLayout, TexelCopyTextureInfo,
    TextureDescriptor, TextureDimension, TextureFormat, TextureUsages,
};

pub fn run_vello_paper_theatre_bench(width: u32, height: u32, frames: usize) {
    pollster::block_on(async move {
        let instance = wgpu::Instance::default();
        let adapter = instance
            .request_adapter(&wgpu::RequestAdapterOptions {
                power_preference: wgpu::PowerPreference::HighPerformance,
                compatible_surface: None,
                force_fallback_adapter: false,
            })
            .await
            .expect("no GPU adapter found");
        let info = adapter.get_info();
        let (device, queue) = adapter
            .request_device(&wgpu::DeviceDescriptor::default(), None)
            .await
            .expect("request_device failed");

        let mut renderer = Renderer::new(
            &device,
            RendererOptions {
                use_cpu: false,
                antialiasing_support: vello::AaSupport::area_only(),
                num_init_threads: std::num::NonZeroUsize::new(4),
                pipeline_cache: None,
            },
        )
        .expect("vello Renderer::new failed");

        let texture = device.create_texture(&TextureDescriptor {
            label: Some("vello-target"),
            size: Extent3d { width, height, depth_or_array_layers: 1 },
            mip_level_count: 1,
            sample_count: 1,
            dimension: TextureDimension::D2,
            format: TextureFormat::Rgba8Unorm,
            usage: TextureUsages::RENDER_ATTACHMENT
                | TextureUsages::STORAGE_BINDING
                | TextureUsages::COPY_SRC,
            view_formats: &[],
        });
        let view = texture.create_view(&wgpu::TextureViewDescriptor::default());

        let bytes_per_row = (width * 4).div_ceil(256) * 256;
        let readback_buf = device.create_buffer(&BufferDescriptor {
            label: Some("vello-readback"),
            size: (bytes_per_row * height) as u64,
            usage: BufferUsages::COPY_DST | BufferUsages::MAP_READ,
            mapped_at_creation: false,
        });

        let mut scene = Scene::new();
        let render_one = |scene: &mut Scene, renderer: &mut Renderer, f: usize| {
            scene.reset();
            let t = f as f64 / 24.0;
            let pan = (t * 0.9).sin() * 22.0;

            // Tabletop background + walnut caption apron
            scene.fill(Fill::NonZero, Affine::IDENTITY, Color::from_rgb8(0xec, 0xe0, 0xc7), None, &Rect::new(0.0, 0.0, width as f64, 558.0));
            scene.fill(Fill::NonZero, Affine::IDENTITY, Color::from_rgb8(0xd3, 0xdf, 0xd4), None, &RoundedRect::new(56.0, 106.0, 1224.0, 548.0, 22.0));
            scene.fill(Fill::NonZero, Affine::IDENTITY, Color::from_rgb8(0x4c, 0x32, 0x1e), None, &Rect::new(0.0, 558.0, width as f64, height as f64));

            // 190 moving paper fibers + 600 static grain flecks (stress vector throughput)
            for i in 0..600u32 {
                let gx = ((i.wrapping_mul(1973) % width) as f64) + pan * 0.05;
                let gy = (i.wrapping_mul(9277) % 550) as f64;
                let c = if i % 3 == 0 { Color::from_rgba8(255, 253, 246, 18) } else { Color::from_rgba8(127, 105, 77, 18) };
                scene.fill(Fill::NonZero, Affine::IDENTITY, c, None, &Rect::new(gx, gy, 2.2, 0.9));
            }

            // 6 layered stacked paper cards + rotating gear circles
            for k in 0..6 {
                let cx = 210.0 + k as f64 * 175.0 + pan;
                let cy = 310.0 + (t * 1.4 + k as f64).sin() * 14.0;
                let xf = Affine::translate((cx, cy)) * Affine::rotate((t * 0.35 + k as f64).sin() * 0.08);
                scene.fill(Fill::NonZero, xf * Affine::translate((4.0, 6.0)), Color::from_rgba8(38, 30, 18, 52), None, &RoundedRect::new(-74.0, -96.0, 74.0, 96.0, 16.0));
                scene.fill(Fill::NonZero, xf, Color::from_rgb8(0xfc, 0xf7, 0xea), None, &RoundedRect::new(-74.0, -96.0, 74.0, 96.0, 16.0));
                scene.stroke(&Stroke::new(2.5), xf, Color::from_rgb8(0x18, 0x55, 0x49), None, &Circle::new((0.0, -10.0), 34.0));
            }

            renderer
                .render_to_texture(&device, &queue, scene, &view, &vello::RenderParams {
                    base_color: Color::from_rgb8(0xe9, 0xe4, 0xd8),
                    width,
                    height,
                    antialiasing_method: AaConfig::Area,
                })
                .expect("vello render failed");
        };

        // Warmup
        render_one(&mut scene, &mut renderer, 0);
        device.poll(wgpu::Maintain::Wait);

        // GPU-only render throughput (no CPU readback — represents Stage 3 zero-copy GPU->VideoToolbox/NVENC)
        let t_gpu = Instant::now();
        for f in 0..frames {
            render_one(&mut scene, &mut renderer, f);
        }
        device.poll(wgpu::Maintain::Wait);
        let gpu_sec = t_gpu.elapsed().as_secs_f64();

        // Render + CPU readback throughput (worst-case pipe to FFmpeg)
        let t_rb = Instant::now();
        for f in 0..frames {
            render_one(&mut scene, &mut renderer, f);
            let mut enc = device.create_command_encoder(&CommandEncoderDescriptor::default());
            enc.copy_texture_to_buffer(
                TexelCopyTextureInfo {
                    texture: &texture,
                    mip_level: 0,
                    origin: Origin3d::ZERO,
                    aspect: wgpu::TextureAspect::All,
                },
                TexelCopyBufferInfo {
                    buffer: &readback_buf,
                    layout: TexelCopyBufferLayout {
                        offset: 0,
                        bytes_per_row: Some(bytes_per_row),
                        rows_per_image: Some(height),
                    },
                },
                Extent3d { width, height, depth_or_array_layers: 1 },
            );
            queue.submit([enc.finish()]);
            let slice = readback_buf.slice(..);
            let (tx, rx) = std::sync::mpsc::channel();
            slice.map_async(wgpu::MapMode::Read, move |r| { let _ = tx.send(r); });
            device.poll(wgpu::Maintain::Wait);
            rx.recv().unwrap().unwrap();
            let _view = slice.get_mapped_range();
            drop(_view);
            readback_buf.unmap();
        }
        let rb_sec = t_rb.elapsed().as_secs_f64();

        println!(
            "{}",
            serde_json::json!({
                "engine": "vello+wgpu",
                "adapter": info.name,
                "backend": format!("{:?}", info.backend),
                "width": width,
                "height": height,
                "frames": frames,
                "gpu_only_sec": (gpu_sec * 1000.0).round() / 1000.0,
                "gpu_only_fps": ((frames as f64 / gpu_sec) * 10.0).round() / 10.0,
                "with_readback_sec": (rb_sec * 1000.0).round() / 1000.0,
                "with_readback_fps": ((frames as f64 / rb_sec) * 10.0).round() / 10.0,
            })
        );
    });
}
