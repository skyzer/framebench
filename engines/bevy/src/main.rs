//! FrameBench Track 3C (T3-C) Dutch Galleon Sunset Ocean World — Bevy 0.20.1 headless raster renderer.
//!
//! Adapted directly from Bevy v0.20.1 `examples/app/headless_renderer.rs`.
//! Loads the exact evaluated 267,416-triangle `galleon_ocean_world.glb`, applies the exact
//! GoldenSun directional light + DeckLantern point lights + 34mm HeroCam orbit + ShipRoot swell
//! roll/heave, and writes 1920x1080 PNG frames (`frame_0000.png`..`frame_{N-1:04d}.png`) for
//! harness canonical x264 encoding & Cycles compatibility gating under `raster-realtime`.

use bevy::{
    app::{AppExit, ScheduleRunnerPlugin},
    asset::{AssetPlugin, UnapprovedPathMode},
    camera::RenderTarget,
    core_pipeline::tonemapping::Tonemapping,
    image::TextureFormatPixelInfo,
    prelude::*,
    render::{
        render_asset::RenderAssets,
        render_resource::{
            Buffer, BufferDescriptor, BufferUsages, CommandEncoderDescriptor, Extent3d, MapMode,
            PollType, TexelCopyBufferInfo, TexelCopyBufferLayout, TextureFormat, TextureUsages,
        },
        renderer::{RenderContext, RenderDevice, RenderGraph, RenderGraphSystems, RenderQueue},
        Extract, Render, RenderApp, RenderSystems,
    },
    window::ExitCondition,
    world_serialization::{WorldAsset, WorldAssetRoot, WorldInstanceReady},
};
use crossbeam_channel::{Receiver, Sender};
use std::{
    f32::consts::PI,
    path::PathBuf,
    sync::{
        atomic::{AtomicBool, Ordering},
        Arc,
    },
    time::Duration,
};

#[derive(Resource, Deref)]
struct MainWorldReceiver(Receiver<Vec<u8>>);

#[derive(Resource, Deref)]
struct RenderWorldSender(Sender<Vec<u8>>);

#[derive(Resource, Clone)]
struct CliConfig {
    glb_path: PathBuf,
    out_dir: PathBuf,
    width: u32,
    height: u32,
    total_frames: u32,
}

#[derive(Resource)]
struct CaptureState {
    scene_ready: bool,
    warmup_ticks: u32,
    posed_frame: u32,
    captured_frames: u32,
    waiting_for_frame: bool,
    base_ship_pos: Vec3,
}

#[derive(Component)]
struct HeroCamera;

#[derive(Component)]
struct GalleonAssetRoot;

#[derive(Component)]
struct LanternLight(usize);

fn parse_cli() -> CliConfig {
    let args: Vec<String> = std::env::args().collect();
    let get = |flag: &str, def: &str| -> String {
        args.iter()
            .position(|a| a == flag)
            .and_then(|i| args.get(i + 1))
            .cloned()
            .unwrap_or_else(|| def.to_string())
    };
    CliConfig {
        glb_path: PathBuf::from(get("--glb", "galleon_ocean_world.glb")),
        out_dir: PathBuf::from(get("--out-dir", "frames")),
        width: get("--width", "1920").parse().unwrap_or(1920),
        height: get("--height", "1080").parse().unwrap_or(1080),
        total_frames: get("--frames", "18").parse().unwrap_or(18),
    }
}

fn camera_pose(frame_idx: u32, total_frames: u32) -> Transform {
    let radius = 54.0_f32;
    let cam_z = 9.2_f32;
    let a0 = (-52.0_f32).to_radians();
    let a1 = (-10.0_f32).to_radians();
    let u = if total_frames > 1 {
        (frame_idx.min(total_frames - 1)) as f32 / (total_frames - 1) as f32
    } else {
        0.0
    };
    let ang = a0 + (a1 - a0) * u;
    let elev = cam_z + 1.8 * (PI * u).sin();
    let pos = Vec3::new(radius * ang.cos(), elev, -radius * ang.sin());
    Transform::from_translation(pos).looking_at(Vec3::new(0.0, 11.8, 2.0), Vec3::Y)
}

fn ship_pose(frame_idx: u32, total_frames: u32, base_pos: Vec3) -> (Vec3, Quat) {
    let u = if total_frames > 1 {
        (frame_idx.min(total_frames - 1)) as f32 / (total_frames - 1) as f32
    } else {
        0.0
    };
    let rx = (1.1_f32 * (2.0 * PI * u).sin()).to_radians();
    let rz = -(2.2_f32 * (2.0 * PI * u).cos()).to_radians();
    let rot = Quat::from_euler(EulerRot::XYZ, rx, 0.0, rz);
    let pos = Vec3::new(base_pos.x, base_pos.y + 0.25 * (2.0 * PI * u).sin(), base_pos.z);
    (pos, rot)
}

fn main() {
    let cfg = parse_cli();
    std::fs::create_dir_all(&cfg.out_dir).expect("create out_dir");

    App::new()
        .insert_resource(cfg.clone())
        .insert_resource(CaptureState {
            scene_ready: false,
            warmup_ticks: 0,
            posed_frame: 0,
            captured_frames: 0,
            waiting_for_frame: false,
            base_ship_pos: Vec3::new(0.097355604, -1.7731107, -3.2889376),
        })
        // Warm golden sunset horizon clear color matching Venice Sunset HDRI backdrop
        .insert_resource(ClearColor(Color::linear_rgb(0.42, 0.27, 0.16)))
        .insert_resource(GlobalAmbientLight {
            color: Color::linear_rgb(1.0, 0.78, 0.56),
            brightness: 650.0,
            affects_lightmapped_meshes: true,
        })
        .add_plugins(
            DefaultPlugins
                .set(AssetPlugin {
                    unapproved_path_mode: UnapprovedPathMode::Allow,
                    ..default()
                })
                .set(WindowPlugin {
                    primary_window: None,
                    exit_condition: ExitCondition::DontExit,
                    ..default()
                }),
        )
        .add_plugins(ImageCopyPlugin)
        .add_plugins(ScheduleRunnerPlugin::run_loop(Duration::from_secs_f64(1.0 / 120.0)))
        .add_systems(Startup, setup)
        .add_observer(on_scene_ready)
        .add_systems(PostUpdate, drive_and_capture)
        .run();
}

fn setup(
    mut commands: Commands,
    cfg: Res<CliConfig>,
    asset_server: Res<AssetServer>,
    mut images: ResMut<Assets<Image>>,
    render_device: Res<RenderDevice>,
) {
    let size = Extent3d {
        width: cfg.width,
        height: cfg.height,
        depth_or_array_layers: 1,
    };
    let mut rt_img =
        Image::new_target_texture(size.width, size.height, TextureFormat::Rgba8UnormSrgb, None);
    rt_img.texture_descriptor.usage |= TextureUsages::COPY_SRC;
    let rt_handle = images.add(rt_img);

    let cpu_img =
        Image::new_target_texture(size.width, size.height, TextureFormat::Rgba8UnormSrgb, None);
    let cpu_handle = images.add(cpu_img);

    commands.spawn(ImageCopier::new(rt_handle.clone(), size, &render_device));
    commands.spawn(ImageToSave(cpu_handle));

    // Load exact evaluated 267,416-triangle Galleon GLB scene
    let glb_abs = std::fs::canonicalize(&cfg.glb_path).unwrap_or_else(|_| cfg.glb_path.clone());
    let scene_handle: Handle<WorldAsset> =
        asset_server.load(GltfAssetLabel::Scene(0).from_asset(glb_abs));
    commands.spawn((WorldAssetRoot(scene_handle), GalleonAssetRoot));

    // Exact GoldenSun directional light
    commands.spawn((
        DirectionalLight {
            color: Color::linear_rgb(1.0, 0.65, 0.3),
            illuminance: 28_000.0,
            shadow_maps_enabled: true,
            ..default()
        },
        Transform::from_xyz(-0.5467 * 80.0, 0.18976 * 80.0, 0.81554 * 80.0)
            .looking_at(Vec3::ZERO, Vec3::Y),
    ));

    // Exact DeckLantern_0 & DeckLantern_1 warm ship lanterns
    commands.spawn((
        PointLight {
            color: Color::linear_rgb(1.0, 0.58, 0.18),
            intensity: 45_000.0,
            range: 20.0,
            shadow_maps_enabled: false,
            ..default()
        },
        Transform::from_xyz(0.0, 5.8 - 1.77311, -9.8),
        LanternLight(0),
    ));
    commands.spawn((
        PointLight {
            color: Color::linear_rgb(1.0, 0.58, 0.18),
            intensity: 20_000.0,
            range: 16.0,
            shadow_maps_enabled: false,
            ..default()
        },
        Transform::from_xyz(0.0, 4.4 - 1.77311, -2.0),
        LanternLight(1),
    ));

    // Exact 34mm lens on 36mm 16:9 sensor -> 33.1704 deg vertical FOV
    let fov_y = 2.0 * ((36.0_f32 * (9.0 / 16.0)) / (2.0 * 34.0)).atan();
    commands.spawn((
        Camera3d::default(),
        Projection::Perspective(PerspectiveProjection {
            fov: fov_y,
            near: 0.1,
            far: 6000.0,
            ..default()
        }),
        RenderTarget::Image(rt_handle.into()),
        Tonemapping::AgX,
        camera_pose(0, cfg.total_frames),
        HeroCamera,
    ));
}

fn on_scene_ready(
    _trigger: On<WorldInstanceReady>,
    mut state: ResMut<CaptureState>,
    mut materials: ResMut<Assets<StandardMaterial>>,
    mut query_nodes: Query<(&Name, &mut Transform, Option<&MeshMaterial3d<StandardMaterial>>)>,
) {
    for (name, tf, mat_handle) in query_nodes.iter_mut() {
        let s = name.as_str();
        if s == "ShipRoot" {
            state.base_ship_pos = tf.translation;
        }
        if s == "OceanSurface" {
            if let Some(mh) = mat_handle {
                if let Some(mut m) = materials.get_mut(&mh.0) {
                    m.base_color = Color::linear_rgb(0.002, 0.014, 0.032);
                    m.perceptual_roughness = 0.075;
                    m.metallic = 0.0;
                    m.reflectance = 0.55;
                }
            }
        }
    }
    state.scene_ready = true;
}

fn drive_and_capture(
    cfg: Res<CliConfig>,
    mut state: ResMut<CaptureState>,
    receiver: Res<MainWorldReceiver>,
    images_to_save: Query<&ImageToSave>,
    mut images: ResMut<Assets<Image>>,
    mut cam_q: Query<&mut Transform, (With<HeroCamera>, Without<Name>, Without<LanternLight>)>,
    mut name_q: Query<(&Name, &mut Transform), (Without<HeroCamera>, Without<LanternLight>)>,
    mut lantern_q: Query<(&LanternLight, &mut Transform), (Without<HeroCamera>, Without<Name>)>,
    mut app_exit: MessageWriter<AppExit>,
) {
    // Drain latest frame from render world
    let mut latest: Option<Vec<u8>> = None;
    while let Ok(buf) = receiver.try_recv() {
        latest = Some(buf);
    }

    if !state.scene_ready {
        return;
    }

    // Give Bevy 4 ticks after SceneInstanceReady so all PBR meshes/textures upload to GPU
    if state.warmup_ticks < 4 {
        state.warmup_ticks += 1;
        apply_frame_transforms(0, cfg.total_frames, state.base_ship_pos, &mut cam_q, &mut name_q, &mut lantern_q);
        state.posed_frame = 0;
        state.waiting_for_frame = true;
        return;
    }

    if state.waiting_for_frame {
        if let Some(image_data) = latest {
            // Save captured PNG for state.captured_frames
            let frame_idx = state.captured_frames;
            for image in images_to_save.iter() {
                let mut img_bytes = images.get_mut(image.id()).unwrap();
                let row_bytes = img_bytes.width() as usize
                    * img_bytes.texture_descriptor.format.pixel_size().unwrap();
                let aligned_row_bytes = RenderDevice::align_copy_bytes_per_row(row_bytes);
                if row_bytes == aligned_row_bytes {
                    img_bytes.data.as_mut().unwrap().clone_from(&image_data);
                } else {
                    img_bytes.data = Some(
                        image_data
                            .chunks(aligned_row_bytes)
                            .take(img_bytes.height() as usize)
                            .flat_map(|row| &row[..row_bytes.min(row.len())])
                            .cloned()
                            .collect(),
                    );
                }
                let dyn_img = img_bytes.clone().try_into_dynamic().expect("into_dynamic").to_rgba8();
                let out_path = cfg.out_dir.join(format!("frame_{:04}.png", frame_idx));
                dyn_img.save(&out_path).expect("save png");
            }
            state.captured_frames += 1;
            if state.captured_frames >= cfg.total_frames {
                app_exit.write(AppExit::Success);
                return;
            }
            // Advance pose to next frame
            let next_f = state.captured_frames;
            apply_frame_transforms(next_f, cfg.total_frames, state.base_ship_pos, &mut cam_q, &mut name_q, &mut lantern_q);
            state.posed_frame = next_f;
            // Skip 1 render pipeline latency frame before saving next frame
            state.waiting_for_frame = false;
        }
    } else {
        // Pipeline settled on posed_frame -> next received frame belongs to posed_frame
        state.waiting_for_frame = true;
    }
}

fn apply_frame_transforms(
    frame_idx: u32,
    total_frames: u32,
    base_ship_pos: Vec3,
    cam_q: &mut Query<&mut Transform, (With<HeroCamera>, Without<Name>, Without<LanternLight>)>,
    name_q: &mut Query<(&Name, &mut Transform), (Without<HeroCamera>, Without<LanternLight>)>,
    lantern_q: &mut Query<(&LanternLight, &mut Transform), (Without<HeroCamera>, Without<Name>)>,
) {
    if let Ok(mut cam_tf) = cam_q.single_mut() {
        *cam_tf = camera_pose(frame_idx, total_frames);
    }
    let (spos, srot) = ship_pose(frame_idx, total_frames, base_ship_pos);
    for (name, mut tf) in name_q.iter_mut() {
        if name.as_str() == "ShipRoot" {
            tf.translation = spos;
            tf.rotation = srot;
        }
    }
    for (l, mut tf) in lantern_q.iter_mut() {
        let local = if l.0 == 0 {
            Vec3::new(0.0, 5.8, -9.8)
        } else {
            Vec3::new(0.0, 4.4, -2.0)
        };
        tf.translation = spos + srot * local;
    }
}

pub struct ImageCopyPlugin;
impl Plugin for ImageCopyPlugin {
    fn build(&self, app: &mut App) {
        let (s, r) = crossbeam_channel::unbounded();
        let render_app = app.insert_resource(MainWorldReceiver(r)).sub_app_mut(RenderApp);
        render_app
            .insert_resource(RenderWorldSender(s))
            .add_systems(ExtractSchedule, image_copy_extract)
            .add_systems(Render, receive_image_from_buffer.after(RenderSystems::Render))
            .add_systems(RenderGraph, image_copy_driver.after(RenderGraphSystems::Submit));
    }
}

#[derive(Clone, Default, Resource, Deref, DerefMut)]
struct ImageCopiers(pub Vec<ImageCopier>);

#[derive(Clone, Component)]
struct ImageCopier {
    buffer: Buffer,
    enabled: Arc<AtomicBool>,
    src_image: Handle<Image>,
}

impl ImageCopier {
    pub fn new(src_image: Handle<Image>, size: Extent3d, render_device: &RenderDevice) -> Self {
        let padded_bytes_per_row = RenderDevice::align_copy_bytes_per_row(size.width as usize * 4);
        let cpu_buffer = render_device.create_buffer(&BufferDescriptor {
            label: None,
            size: padded_bytes_per_row as u64 * size.height as u64,
            usage: BufferUsages::MAP_READ | BufferUsages::COPY_DST,
            mapped_at_creation: false,
        });
        Self {
            buffer: cpu_buffer,
            src_image,
            enabled: Arc::new(AtomicBool::new(true)),
        }
    }
    pub fn enabled(&self) -> bool {
        self.enabled.load(Ordering::Relaxed)
    }
}

#[derive(Component, Deref, DerefMut)]
struct ImageToSave(Handle<Image>);

fn image_copy_extract(mut commands: Commands, image_copiers: Extract<Query<&ImageCopier>>) {
    commands.insert_resource(ImageCopiers(image_copiers.iter().cloned().collect()));
}

fn image_copy_driver(
    render_context: RenderContext,
    image_copiers: Res<ImageCopiers>,
    render_queue: Res<RenderQueue>,
    gpu_images: Res<RenderAssets<bevy::render::texture::GpuImage>>,
) {
    for image_copier in image_copiers.iter() {
        if !image_copier.enabled() {
            continue;
        }
        let Some(src_image) = gpu_images.get(&image_copier.src_image) else {
            continue;
        };
        let mut encoder = render_context
            .render_device()
            .create_command_encoder(&CommandEncoderDescriptor::default());
        let block_dimensions = src_image.texture_descriptor.format.block_dimensions();
        let block_size = src_image.texture_descriptor.format.block_copy_size(None).unwrap();
        let padded_bytes_per_row = RenderDevice::align_copy_bytes_per_row(
            (src_image.texture_descriptor.size.width as usize / block_dimensions.0 as usize)
                * block_size as usize,
        );
        encoder.copy_texture_to_buffer(
            src_image.texture.as_image_copy(),
            TexelCopyBufferInfo {
                buffer: &image_copier.buffer,
                layout: TexelCopyBufferLayout {
                    offset: 0,
                    bytes_per_row: Some(
                        std::num::NonZero::<u32>::new(padded_bytes_per_row as u32)
                            .unwrap()
                            .into(),
                    ),
                    rows_per_image: None,
                },
            },
            src_image.texture_descriptor.size,
        );
        render_queue.submit(std::iter::once(encoder.finish()));
    }
}

fn receive_image_from_buffer(
    image_copiers: Res<ImageCopiers>,
    render_device: Res<RenderDevice>,
    sender: Res<RenderWorldSender>,
) {
    for image_copier in image_copiers.0.iter() {
        if !image_copier.enabled() {
            continue;
        }
        let buffer_slice = image_copier.buffer.slice(..);
        let (s, r) = crossbeam_channel::bounded(1);
        buffer_slice.map_async(MapMode::Read, move |res| {
            let _ = s.send(res);
        });
        render_device
            .poll(PollType::wait_indefinitely())
            .expect("poll device");
        r.recv().expect("recv map_async").expect("map_async ok");
        let _ = sender.send(buffer_slice.get_mapped_range().unwrap().to_vec());
        image_copier.buffer.unmap();
    }
}
