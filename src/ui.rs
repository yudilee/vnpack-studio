use crate::runner::{
    detect_source, discover_sample_packs, find_tools_root, spawn_picker, start_conversion,
    suggest_output_path, ConvertRequest, EngineKind, JobEvent, PickerKind, PickerResult,
    RunningHandle,
};
use crate::vnpack::{LoadedPack, PackInfo};
use eframe::egui;
use std::fs;
use std::path::{Path, PathBuf};
use std::process::Command;
use std::sync::mpsc::{self, Receiver, Sender};

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum AppTab {
    Convert,
    Inspect,
}

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
enum JobStatus {
    Idle,
    Running,
    Succeeded,
    Failed,
}

pub struct StudioApp {
    tools_root: PathBuf,
    active_tab: AppTab,
    dark_mode: bool,
    theme_applied: Option<bool>,

    // Convert state
    source_input: String,
    output_input: String,
    engine: EngineKind,
    auto_detected: Option<EngineKind>,
    renpy_gray: bool,
    renpy_strict: bool,
    renpy_disasm: bool,
    cs_embed_images: bool,
    cs_max_img_w: u16,
    cs_max_img_h: u16,
    cs_only_scenes: String,

    status: JobStatus,
    logs: Vec<String>,
    last_output: Option<PathBuf>,
    toast: Option<(String, bool)>,
    running: Option<RunningHandle>,
    job_tx: Sender<JobEvent>,
    job_rx: Receiver<JobEvent>,

    // Picker channels
    picker_tx: Sender<PickerResult>,
    picker_rx: Receiver<PickerResult>,

    // Inspect / Preview state
    inspect_input: String,
    loaded_pack: Option<LoadedPack>,
    inspect_error: Option<String>,
    v1_frame_idx: usize,
    v1_show_band: bool,
    v2_img_idx: usize,
    preview_tex: Option<egui::TextureHandle>,
    preview_label: String,
    sample_packs: Vec<PathBuf>,
}

impl StudioApp {
    pub fn new(
        cc: &eframe::CreationContext<'_>,
        initial_open: Option<PathBuf>,
        initial_tab: Option<AppTab>,
    ) -> Self {
        let tools_root = find_tools_root();
        let (job_tx, job_rx) = mpsc::channel();
        let (picker_tx, picker_rx) = mpsc::channel();
        let sample_packs = discover_sample_packs(&tools_root);

        let mut app = Self {
            tools_root: tools_root.clone(),
            active_tab: initial_tab.unwrap_or(AppTab::Convert),
            dark_mode: false,
            theme_applied: None,
            source_input: String::new(),
            output_input: String::new(),
            engine: EngineKind::RenPy,
            auto_detected: None,
            renpy_gray: true,
            renpy_strict: false,
            renpy_disasm: false,
            cs_embed_images: true,
            cs_max_img_w: 416,
            cs_max_img_h: 230,
            cs_only_scenes: String::new(),
            status: JobStatus::Idle,
            logs: vec![format!("Tools directory: {}", tools_root.display())],
            last_output: None,
            toast: None,
            running: None,
            job_tx,
            job_rx,
            picker_tx,
            picker_rx,
            inspect_input: String::new(),
            loaded_pack: None,
            inspect_error: None,
            v1_frame_idx: 0,
            v1_show_band: true,
            v2_img_idx: 0,
            preview_tex: None,
            preview_label: String::new(),
            sample_packs,
        };

        app.apply_theme(&cc.egui_ctx);

        if let Some(p) = initial_open {
            app.load_pack_for_inspect(&cc.egui_ctx, &p);
            if initial_tab.is_none() {
                app.active_tab = AppTab::Inspect;
            }
        } else if let Some(first) = app.sample_packs.first().cloned() {
            app.inspect_input = first.to_string_lossy().into_owned();
        }
        app
    }

    fn apply_theme(&mut self, ctx: &egui::Context) {
        if self.theme_applied == Some(self.dark_mode) {
            return;
        }
        let mut style = (*ctx.style()).clone();
        style.spacing.item_spacing = egui::vec2(8.0, 7.0);
        style.spacing.button_padding = egui::vec2(12.0, 6.0);
        style.spacing.interact_size.y = 28.0;

        if self.dark_mode {
            let mut v = egui::Visuals::dark();
            v.panel_fill = egui::Color32::from_rgb(22, 24, 28);
            v.window_fill = egui::Color32::from_rgb(28, 31, 36);
            v.extreme_bg_color = egui::Color32::from_rgb(16, 18, 21);
            v.faint_bg_color = egui::Color32::from_rgb(33, 37, 44);
            v.selection.bg_fill = egui::Color32::from_rgb(66, 122, 178);
            v.widgets.inactive.bg_fill = egui::Color32::from_rgb(42, 46, 54);
            v.widgets.inactive.weak_bg_fill = egui::Color32::from_rgb(36, 40, 48);
            style.visuals = v;
        } else {
            let mut v = egui::Visuals::light();
            v.panel_fill = egui::Color32::from_rgb(244, 242, 236); // Warm e-ink paper canvas
            v.window_fill = egui::Color32::from_rgb(252, 251, 248);
            v.extreme_bg_color = egui::Color32::from_rgb(255, 255, 255);
            v.faint_bg_color = egui::Color32::from_rgb(236, 233, 224);
            let ink = egui::Color32::from_rgb(29, 31, 35);
            v.widgets.noninteractive.fg_stroke = egui::Stroke::new(1.0_f32, ink);
            v.widgets.inactive.fg_stroke = egui::Stroke::new(1.0_f32, ink);
            v.widgets.hovered.fg_stroke = egui::Stroke::new(1.0_f32, ink);
            v.widgets.active.fg_stroke = egui::Stroke::new(1.0_f32, ink);
            v.selection.bg_fill = egui::Color32::from_rgb(46, 90, 136);
            v.selection.stroke = egui::Stroke::new(1.0_f32, egui::Color32::WHITE);
            v.widgets.inactive.bg_fill = egui::Color32::from_rgb(235, 232, 224);
            v.widgets.inactive.weak_bg_fill = egui::Color32::from_rgb(239, 236, 229);
            v.widgets.inactive.bg_stroke =
                egui::Stroke::new(1.0_f32, egui::Color32::from_rgb(212, 208, 198));
            v.widgets.hovered.bg_fill = egui::Color32::from_rgb(225, 222, 213);
            v.widgets.active.bg_fill = egui::Color32::from_rgb(210, 206, 196);
            style.visuals = v;
        }
        ctx.set_style(style);
        self.theme_applied = Some(self.dark_mode);
    }

    fn card_frame(&self) -> egui::Frame {
        let (bg, border) = if self.dark_mode {
            (
                egui::Color32::from_rgb(31, 34, 41),
                egui::Color32::from_rgb(55, 60, 70),
            )
        } else {
            (
                egui::Color32::from_rgb(254, 253, 250),
                egui::Color32::from_rgb(218, 214, 204),
            )
        };
        egui::Frame::none()
            .fill(bg)
            .stroke(egui::Stroke::new(1.0_f32, border))
            .rounding(egui::Rounding::same(8.0))
            .inner_margin(egui::Margin::same(14.0))
    }

    fn accent_color(&self) -> egui::Color32 {
        if self.dark_mode {
            egui::Color32::from_rgb(76, 134, 192)
        } else {
            egui::Color32::from_rgb(46, 90, 136)
        }
    }

    fn muted_color(&self) -> egui::Color32 {
        if self.dark_mode {
            egui::Color32::from_rgb(154, 160, 170)
        } else {
            egui::Color32::from_rgb(98, 102, 108)
        }
    }

    fn set_source_path(&mut self, path: &Path) {
        self.source_input = path.to_string_lossy().into_owned();
        if let Some((kind, resolved)) = detect_source(path) {
            self.engine = kind;
            self.auto_detected = Some(kind);
            if self.output_input.trim().is_empty() {
                self.output_input = suggest_output_path(&resolved)
                    .to_string_lossy()
                    .into_owned();
            }
        } else {
            self.auto_detected = None;
            if self.output_input.trim().is_empty() {
                self.output_input = suggest_output_path(path).to_string_lossy().into_owned();
            }
        }
    }

    fn load_pack_for_inspect(&mut self, ctx: &egui::Context, path: &Path) {
        self.inspect_input = path.to_string_lossy().into_owned();
        self.preview_tex = None;
        self.preview_label.clear();
        self.v1_frame_idx = 0;
        self.v2_img_idx = 0;

        match LoadedPack::open(path) {
            Ok(pack) => {
                self.inspect_error = None;
                self.loaded_pack = Some(pack);
                self.refresh_preview_texture(ctx);
            }
            Err(err) => {
                self.loaded_pack = None;
                self.inspect_error = Some(err);
            }
        }
    }

    fn refresh_preview_texture(&mut self, ctx: &egui::Context) {
        let Some(pack) = &self.loaded_pack else {
            self.preview_tex = None;
            self.preview_label.clear();
            return;
        };
        match &pack.info {
            PackInfo::V1 { assets, .. } => {
                if assets.is_empty() {
                    self.preview_tex = None;
                    self.preview_label = "No frames in pack".into();
                    return;
                }
                let idx = self.v1_frame_idx.min(assets.len() - 1);
                self.v1_frame_idx = idx;
                let a = &assets[idx];
                let fmt_name = match a.format {
                    0 => "1-Bit Raw",
                    1 => "1-Bit PackBits",
                    2 => "4-Level Grayscale",
                    _ => "Unknown",
                };
                self.preview_label = format!(
                    "Frame #{idx}: {} · {}×{} · {} · {:.1} KB",
                    a.name,
                    a.w,
                    a.h,
                    fmt_name,
                    a.len as f64 / 1024.0
                );
                match pack.decode_v1_frame_rgba(idx, self.v1_show_band) {
                    Ok((w, h, rgba)) => {
                        let img = egui::ColorImage::from_rgba_unmultiplied([w, h], &rgba);
                        self.preview_tex = Some(ctx.load_texture(
                            "vn_preview_tex",
                            img,
                            egui::TextureOptions::NEAREST,
                        ));
                    }
                    Err(e) => {
                        self.preview_tex = None;
                        self.preview_label = format!("Decode error: {e}");
                    }
                }
            }
            PackInfo::V2 { images, .. } => {
                if images.is_empty() {
                    self.preview_tex = None;
                    self.preview_label = "Text-only ChoiceScript v2 pack (no embedded images)".into();
                    return;
                }
                let idx = self.v2_img_idx.min(images.len() - 1);
                self.v2_img_idx = idx;
                let im = &images[idx];
                let align_str = match im.align {
                    1 => "left",
                    2 => "right",
                    _ => "center",
                };
                self.preview_label = format!(
                    "Image #{idx}: {} · {}×{} · align={} · {:.1} KB",
                    im.name,
                    im.w,
                    im.h,
                    align_str,
                    im.data_len as f64 / 1024.0
                );
                match pack.decode_v2_image_rgba(idx) {
                    Ok((w, h, rgba)) => {
                        let img = egui::ColorImage::from_rgba_unmultiplied([w, h], &rgba);
                        self.preview_tex = Some(ctx.load_texture(
                            "vn_preview_tex",
                            img,
                            egui::TextureOptions::NEAREST,
                        ));
                    }
                    Err(e) => {
                        self.preview_tex = None;
                        self.preview_label = format!("Decode error: {e}");
                    }
                }
            }
        }
    }

    fn poll_channels(&mut self, ctx: &egui::Context) {
        while let Ok(ev) = self.job_rx.try_recv() {
            match ev {
                JobEvent::LogLine(line) => {
                    self.logs.push(line);
                }
                JobEvent::Finished { ok, code, out_path } => {
                    self.running = None;
                    if ok {
                        self.status = JobStatus::Succeeded;
                        self.last_output = Some(out_path.clone());
                        let sz = fs::metadata(&out_path).map(|m| m.len()).unwrap_or(0);
                        self.toast = Some((
                            format!("Built {} ({:.1} KB)", out_path.display(), sz as f64 / 1024.0),
                            true,
                        ));
                        self.logs.push(format!("--- Done (exit {code}) ---"));
                        self.sample_packs = discover_sample_packs(&self.tools_root);
                    } else {
                        self.status = JobStatus::Failed;
                        self.toast = Some((format!("Conversion failed (exit {code})"), false));
                        self.logs.push(format!("--- Failed (exit {code}) ---"));
                    }
                }
            }
        }

        while let Ok(res) = self.picker_rx.try_recv() {
            let Some(path) = res.path else { continue };
            match res.kind {
                PickerKind::SourceDir => {
                    self.set_source_path(&path);
                }
                PickerKind::SaveVnpack => {
                    self.output_input = path.to_string_lossy().into_owned();
                }
                PickerKind::OpenVnpack => {
                    self.load_pack_for_inspect(ctx, &path);
                    self.active_tab = AppTab::Inspect;
                }
                PickerKind::CopyToSdDir => {
                    if let Some(src) = &self.last_output {
                        if let Some(fname) = src.file_name() {
                            let dst = path.join(fname);
                            match fs::copy(src, &dst) {
                                Ok(bytes) => {
                                    self.toast = Some((
                                        format!("Copied {:.1} KB -> {}", bytes as f64 / 1024.0, dst.display()),
                                        true,
                                    ));
                                }
                                Err(e) => {
                                    self.toast = Some((format!("Copy failed: {e}"), false));
                                }
                            }
                        }
                    }
                }
            }
        }
    }

    fn handle_dropped_files(&mut self, ctx: &egui::Context) {
        let dropped = ctx.input(|i| i.raw.dropped_files.clone());
        for f in dropped {
            if let Some(path) = f.path {
                if path.is_dir() {
                    self.set_source_path(&path);
                    self.active_tab = AppTab::Convert;
                } else if path.is_file() {
                    self.load_pack_for_inspect(ctx, &path);
                    self.active_tab = AppTab::Inspect;
                }
            }
        }
    }

    fn trigger_conversion(&mut self, ctx: &egui::Context) {
        let raw_src = PathBuf::from(self.source_input.trim());
        if !raw_src.is_dir() {
            self.toast = Some(("Select a valid source directory first".into(), false));
            return;
        }
        let resolved_src = match (self.engine, detect_source(&raw_src)) {
            (EngineKind::RenPy, Some((EngineKind::RenPy, p))) => p,
            (EngineKind::ChoiceScript, Some((EngineKind::ChoiceScript, p))) => p,
            _ => raw_src.clone(),
        };
        let out_path = if self.output_input.trim().is_empty() {
            let p = suggest_output_path(&resolved_src);
            self.output_input = p.to_string_lossy().into_owned();
            p
        } else {
            PathBuf::from(self.output_input.trim())
        };

        self.logs.clear();
        self.toast = None;
        self.status = JobStatus::Running;
        let req = ConvertRequest {
            engine: self.engine,
            source_dir: resolved_src,
            out_path,
            renpy_gray: self.renpy_gray,
            renpy_strict: self.renpy_strict,
            renpy_disasm: self.renpy_disasm,
            cs_embed_images: self.cs_embed_images,
            cs_max_img_w: self.cs_max_img_w,
            cs_max_img_h: self.cs_max_img_h,
            cs_only_scenes: self.cs_only_scenes.clone(),
        };
        match start_conversion(&self.tools_root, req, ctx.clone(), self.job_tx.clone()) {
            Ok(h) => self.running = Some(h),
            Err(e) => {
                self.status = JobStatus::Failed;
                self.logs.push(e.clone());
                self.toast = Some((e, false));
            }
        }
    }

    fn render_sidebar(&mut self, ctx: &egui::Context) {
        egui::SidePanel::left("studio_sidebar")
            .resizable(false)
            .exact_width(204.0)
            .show(ctx, |ui| {
                ui.add_space(10.0);
                ui.heading(egui::RichText::new("VNPack Studio").strong().size(19.0));
                ui.label(
                    egui::RichText::new("Xteink X3 · X4 Pack Tool")
                        .size(11.5)
                        .color(self.muted_color()),
                );
                ui.add_space(10.0);
                ui.separator();
                ui.add_space(6.0);

                for (tab, label) in [
                    (AppTab::Convert, "Convert Project"),
                    (AppTab::Inspect, "Inspect & Preview"),
                ] {
                    let selected = self.active_tab == tab;
                    let text = if selected {
                        egui::RichText::new(label).strong().color(egui::Color32::WHITE)
                    } else {
                        egui::RichText::new(label)
                    };
                    let btn = if selected {
                        egui::Button::new(text).fill(self.accent_color())
                    } else {
                        egui::Button::new(text)
                    };
                    if ui.add_sized([ui.available_width(), 32.0], btn).clicked() {
                        self.active_tab = tab;
                    }
                }

                ui.add_space(14.0);
                ui.horizontal(|ui| {
                    ui.label(
                        egui::RichText::new("Quick Open Packs")
                            .size(11.5)
                            .strong()
                            .color(self.muted_color()),
                    );
                    if ui.small_button("Refresh").clicked() {
                        self.sample_packs = discover_sample_packs(&self.tools_root);
                    }
                });
                ui.add_space(4.0);

                let packs = self.sample_packs.clone();
                let mut open_req: Option<PathBuf> = None;
                egui::ScrollArea::vertical()
                    .id_salt("quick_packs")
                    .max_height(ui.available_height() - 62.0)
                    .show(ui, |ui| {
                        if packs.is_empty() {
                            ui.label(
                                egui::RichText::new("No .vnpack files found yet.")
                                    .size(11.0)
                                    .color(self.muted_color()),
                            );
                        }
                        for p in packs {
                            let fname = p
                                .file_name()
                                .and_then(|s| s.to_str())
                                .unwrap_or("pack.vnpack");
                            let is_cur = self
                                .loaded_pack
                                .as_ref()
                                .is_some_and(|lp| lp.path == p);
                            if ui
                                .selectable_label(is_cur, fname)
                                .on_hover_text(p.to_string_lossy().as_ref())
                                .clicked()
                            {
                                open_req = Some(p);
                            }
                        }
                    });
                if let Some(p) = open_req {
                    self.load_pack_for_inspect(ctx, &p);
                    self.active_tab = AppTab::Inspect;
                }

                ui.with_layout(egui::Layout::bottom_up(egui::Align::LEFT), |ui| {
                    ui.add_space(8.0);
                    let lbl = if self.dark_mode {
                        "Theme: Night Ink"
                    } else {
                        "Theme: Paper & Ink"
                    };
                    if ui
                        .add_sized([ui.available_width(), 28.0], egui::Button::new(lbl))
                        .clicked()
                    {
                        self.dark_mode = !self.dark_mode;
                        self.apply_theme(ctx);
                    }
                });
            });
    }

    fn render_convert_tab(&mut self, ctx: &egui::Context, ui: &mut egui::Ui) {
        ui.heading("Convert Game to .vnpack");
        ui.label(
            egui::RichText::new(
                "Drop a Ren'Py game folder or ChoiceScript scenes folder anywhere, configure e-ink options, and build.",
            )
            .size(12.5)
            .color(self.muted_color()),
        );
        ui.add_space(8.0);

        // Card 1: Source & Engine
        self.card_frame().show(ui, |ui| {
            ui.label(egui::RichText::new("1. Source & Engine").strong().size(14.0));
            ui.add_space(4.0);

            ui.horizontal(|ui| {
                ui.label("Source Folder:");
                let resp = ui.add(
                    egui::TextEdit::singleline(&mut self.source_input)
                        .desired_width(ui.available_width() - 140.0)
                        .hint_text("/path/to/renpy_game  or  /path/to/scenes"),
                );
                if resp.changed() {
                    let p = PathBuf::from(self.source_input.trim());
                    if p.is_dir() {
                        if let Some((k, _)) = detect_source(&p) {
                            self.engine = k;
                            self.auto_detected = Some(k);
                        }
                    }
                }
                if ui.button("Browse Folder…").clicked() {
                    let init = if self.source_input.is_empty() {
                        Some(self.tools_root.clone())
                    } else {
                        Some(PathBuf::from(&self.source_input))
                    };
                    spawn_picker(
                        PickerKind::SourceDir,
                        init,
                        ctx.clone(),
                        self.picker_tx.clone(),
                    );
                }
            });

            ui.add_space(4.0);
            ui.horizontal(|ui| {
                ui.label("Engine:");
                for kind in [EngineKind::RenPy, EngineKind::ChoiceScript] {
                    ui.selectable_value(&mut self.engine, kind, kind.label());
                }
                if let Some(det) = self.auto_detected {
                    ui.label(
                        egui::RichText::new(format!("Detected: {}", det.label()))
                            .size(11.5)
                            .color(self.accent_color()),
                    );
                }
            });
        });

        ui.add_space(8.0);

        // Card 2: Engine Options & Output
        self.card_frame().show(ui, |ui| {
            ui.set_min_width(ui.available_width());
            ui.label(
                egui::RichText::new("2. Conversion Options & Output")
                    .strong()
                    .size(14.0),
            );
            ui.add_space(4.0);

            match self.engine {
                EngineKind::RenPy => {
                    ui.horizontal(|ui| {
                        ui.label("E-Ink Art Mode:");
                        ui.selectable_value(&mut self.renpy_gray, false, "1-Bit Dither (fast)");
                        ui.selectable_value(
                            &mut self.renpy_gray,
                            true,
                            "4-Level Grayscale (X3 / X4 CGs)",
                        );
                    });
                    ui.horizontal(|ui| {
                        ui.checkbox(&mut self.renpy_strict, "Strict mode (--strict)");
                        ui.checkbox(
                            &mut self.renpy_disasm,
                            "Write disassembly (.disasm.txt)",
                        );
                    });
                }
                EngineKind::ChoiceScript => {
                    ui.horizontal(|ui| {
                        ui.checkbox(&mut self.cs_embed_images, "Embed *image assets (1-bit PackBits)");
                        ui.add_enabled_ui(self.cs_embed_images, |ui| {
                            ui.label("Max W:");
                            ui.add(
                                egui::DragValue::new(&mut self.cs_max_img_w)
                                    .range(160..=448)
                                    .speed(4)
                                    .suffix(" px"),
                            );
                            ui.label("Max H:");
                            ui.add(
                                egui::DragValue::new(&mut self.cs_max_img_h)
                                    .range(80..=300)
                                    .speed(4)
                                    .suffix(" px"),
                            );
                        });
                    });
                    ui.horizontal(|ui| {
                        ui.label("Only scenes (optional):");
                        ui.add(
                            egui::TextEdit::singleline(&mut self.cs_only_scenes)
                                .desired_width(280.0)
                                .hint_text("comma-separated, e.g. startup,prologue"),
                        );
                    });
                }
            }

            ui.add_space(6.0);
            ui.horizontal(|ui| {
                ui.label("Output .vnpack:");
                ui.add(
                    egui::TextEdit::singleline(&mut self.output_input)
                        .desired_width(ui.available_width() - 120.0)
                        .hint_text("/path/to/output.vnpack"),
                );
                if ui.button("Save As…").clicked() {
                    let init = if self.output_input.is_empty() {
                        Some(PathBuf::from("story.vnpack"))
                    } else {
                        Some(PathBuf::from(&self.output_input))
                    };
                    spawn_picker(
                        PickerKind::SaveVnpack,
                        init,
                        ctx.clone(),
                        self.picker_tx.clone(),
                    );
                }
            });
        });

        ui.add_space(8.0);

        // Action bar
        ui.horizontal(|ui| {
            let is_running = self.status == JobStatus::Running;
            if is_running {
                if ui
                    .add_sized(
                        [160.0, 34.0],
                        egui::Button::new(egui::RichText::new("Cancel Build").strong()),
                    )
                    .clicked()
                {
                    if let Some(h) = &self.running {
                        h.cancel();
                    }
                }
                ui.spinner();
                ui.label("Compiling pack...");
            } else {
                let go = egui::Button::new(
                    egui::RichText::new("Convert to .vnpack")
                        .strong()
                        .color(egui::Color32::WHITE),
                )
                .fill(self.accent_color());
                if ui.add_sized([180.0, 34.0], go).clicked() {
                    self.trigger_conversion(ctx);
                }
            }

            if let Some((msg, ok)) = &self.toast {
                let col = if *ok {
                    egui::Color32::from_rgb(38, 132, 74)
                } else {
                    egui::Color32::from_rgb(185, 52, 48)
                };
                ui.label(egui::RichText::new(msg).strong().color(col));
            }
        });

        if self.status == JobStatus::Succeeded {
            if let Some(out) = self.last_output.clone() {
                ui.add_space(4.0);
                ui.horizontal(|ui| {
                    if ui.button("Inspect Output").clicked() {
                        self.load_pack_for_inspect(ctx, &out);
                        self.active_tab = AppTab::Inspect;
                    }
                    if ui.button("Copy to SD Card…").clicked() {
                        spawn_picker(
                            PickerKind::CopyToSdDir,
                            None,
                            ctx.clone(),
                            self.picker_tx.clone(),
                        );
                    }
                    if ui.button("Open Folder").clicked() {
                        if let Some(dir) = out.parent() {
                            let _ = Command::new("xdg-open").arg(dir).spawn();
                        }
                    }
                });
            }
        }

        ui.add_space(8.0);

        // Log console card
        self.card_frame().show(ui, |ui| {
            ui.horizontal(|ui| {
                ui.label(egui::RichText::new("Build Log").strong().size(13.5));
                ui.with_layout(egui::Layout::right_to_left(egui::Align::Center), |ui| {
                    if ui.small_button("Clear").clicked() {
                        self.logs.clear();
                    }
                    if ui.small_button("Copy").clicked() {
                        ctx.copy_text(self.logs.join("\n"));
                    }
                });
            });
            ui.separator();
            egui::ScrollArea::vertical()
                .id_salt("build_log_scroll")
                .stick_to_bottom(true)
                .max_height(ui.available_height().max(140.0))
                .show(ui, |ui| {
                    for line in &self.logs {
                        ui.label(egui::RichText::new(line).monospace().size(11.5));
                    }
                });
        });
    }

    fn metric_pill(&self, ui: &mut egui::Ui, label: &str, value: &str) {
        self.card_frame().inner_margin(egui::Margin::symmetric(10.0, 7.0)).show(ui, |ui| {
            ui.label(
                egui::RichText::new(label)
                    .size(10.5)
                    .color(self.muted_color()),
            );
            ui.label(egui::RichText::new(value).strong().size(13.5));
        });
    }

    fn render_inspect_tab(&mut self, ctx: &egui::Context, ui: &mut egui::Ui) {
        ui.horizontal(|ui| {
            ui.heading("Inspect & Visual Preview");
            ui.with_layout(egui::Layout::right_to_left(egui::Align::Center), |ui| {
                if ui.button("Open .vnpack…").clicked() {
                    spawn_picker(
                        PickerKind::OpenVnpack,
                        Some(self.tools_root.clone()),
                        ctx.clone(),
                        self.picker_tx.clone(),
                    );
                }
                if ui.button("Load Path").clicked() {
                    let p = PathBuf::from(self.inspect_input.trim());
                    self.load_pack_for_inspect(ctx, &p);
                }
                ui.add(
                    egui::TextEdit::singleline(&mut self.inspect_input)
                        .desired_width(340.0)
                        .hint_text("/path/to/story.vnpack"),
                );
            });
        });
        ui.add_space(6.0);

        if let Some(err) = &self.inspect_error {
            self.card_frame().show(ui, |ui| {
                ui.label(
                    egui::RichText::new(format!("Error: {err}"))
                        .strong()
                        .color(egui::Color32::from_rgb(185, 52, 48)),
                );
            });
            return;
        }

        let Some(pack) = &self.loaded_pack else {
            self.card_frame().show(ui, |ui| {
                ui.label(
                    egui::RichText::new(
                        "Pick a .vnpack file from the left sidebar, click 'Open .vnpack…', or drop a .vnpack file into this window.",
                    )
                    .color(self.muted_color()),
                );
            });
            return;
        };

        let size_str = if pack.file_size >= 1024 * 1024 {
            format!("{:.2} MB", pack.file_size as f64 / 1048576.0)
        } else {
            format!("{:.1} KB", pack.file_size as f64 / 1024.0)
        };

        match pack.info.clone() {
            PackInfo::V1 {
                screen_w,
                screen_h,
                band_y,
                band_h,
                insn_count,
                choice_count,
                str_count,
                has_grayscale,
                assets,
                meta,
            } => {
                ui.horizontal_wrapped(|ui| {
                    self.metric_pill(
                        ui,
                        "FORMAT",
                        if has_grayscale {
                            "Ren'Py v1 (4-Gray)"
                        } else {
                            "Ren'Py v1 (1-Bit)"
                        },
                    );
                    self.metric_pill(ui, "SIZE", &size_str);
                    self.metric_pill(ui, "SCREEN", &format!("{screen_w}×{screen_h}"));
                    self.metric_pill(ui, "FRAMES", &assets.len().to_string());
                    self.metric_pill(ui, "INSNS", &insn_count.to_string());
                    self.metric_pill(ui, "CHOICES", &choice_count.to_string());
                    self.metric_pill(ui, "STRINGS", &str_count.to_string());
                });
                ui.add_space(8.0);

                ui.columns(2, |cols| {
                    // Left: E-Ink Preview
                    self.card_frame().show(&mut cols[0], |ui| {
                        ui.horizontal(|ui| {
                            if ui.button("Prev").clicked() && !assets.is_empty() {
                                self.v1_frame_idx = if self.v1_frame_idx == 0 {
                                    assets.len() - 1
                                } else {
                                    self.v1_frame_idx - 1
                                };
                                self.refresh_preview_texture(ctx);
                            }
                            if ui.button("Next").clicked() && !assets.is_empty() {
                                self.v1_frame_idx = (self.v1_frame_idx + 1) % assets.len();
                                self.refresh_preview_texture(ctx);
                            }
                            if ui
                                .checkbox(&mut self.v1_show_band, "X4 Dialogue Band")
                                .changed()
                            {
                                self.refresh_preview_texture(ctx);
                            }
                        });
                        ui.label(
                            egui::RichText::new(&self.preview_label)
                                .size(11.5)
                                .color(self.muted_color()),
                        );
                        ui.add_space(4.0);
                        if let Some(tex) = &self.preview_tex {
                            let avail = ui.available_width().max(240.0);
                            let sz = tex.size_vec2();
                            let scale = (avail / sz.x).min(340.0 / sz.y);
                            let draw_sz = sz * scale;
                            egui::Frame::none()
                                .stroke(egui::Stroke::new(2.0_f32, egui::Color32::from_rgb(55, 58, 64)))
                                .show(ui, |ui| {
                                    ui.image((tex.id(), draw_sz));
                                });
                        }
                        ui.add_space(4.0);
                        ui.label(
                            egui::RichText::new(format!(
                                "Text Band: y={band_y}, h={band_h} px · Landscape 800×480"
                            ))
                            .size(11.0)
                            .color(self.muted_color()),
                        );
                    });

                    // Right: Frames & Compiler Diagnostics
                    self.card_frame().show(&mut cols[1], |ui| {
                        ui.label(
                            egui::RichText::new(format!(
                                "Title: {} ({})",
                                if meta.title.is_empty() { "untitled" } else { &meta.title },
                                meta.generator
                            ))
                            .strong(),
                        );
                        ui.label(
                            egui::RichText::new(format!(
                                "Refused: {}   Dropped: {}   Warnings: {}",
                                meta.refused.len(),
                                meta.dropped.len(),
                                meta.warnings.len()
                            ))
                            .size(12.0)
                            .color(self.muted_color()),
                        );
                        ui.separator();
                        ui.label(egui::RichText::new("Frames").strong().size(12.5));
                        egui::ScrollArea::vertical()
                            .id_salt("v1_frames_scroll")
                            .max_height(260.0)
                            .show(ui, |ui| {
                                let mut picked = None;
                                for (i, a) in assets.iter().enumerate() {
                                    let fmt_tag = if a.format == 2 {
                                        "4-gray"
                                    } else if a.format == 1 {
                                        "rle"
                                    } else {
                                        "raw"
                                    };
                                    let line = format!("#{i} {} [{} {:.1}K]", a.name, fmt_tag, a.len as f64 / 1024.0);
                                    if ui.selectable_label(i == self.v1_frame_idx, line).clicked() {
                                        picked = Some(i);
                                    }
                                }
                                if let Some(i) = picked {
                                    self.v1_frame_idx = i;
                                    self.refresh_preview_texture(ctx);
                                }
                            });
                    });
                });
            }
            PackInfo::V2 {
                title,
                author,
                insn_count,
                expr_count,
                str_count,
                scene_count,
                var_count,
                has_stats_scene,
                scenes,
                images,
            } => {
                ui.horizontal_wrapped(|ui| {
                    self.metric_pill(ui, "FORMAT", "ChoiceScript v2");
                    self.metric_pill(ui, "SIZE", &size_str);
                    self.metric_pill(ui, "INSNS", &insn_count.to_string());
                    self.metric_pill(ui, "EXPRS", &expr_count.to_string());
                    self.metric_pill(ui, "STRINGS", &str_count.to_string());
                    self.metric_pill(ui, "SCENES", &scene_count.to_string());
                    self.metric_pill(ui, "VARS", &var_count.to_string());
                    self.metric_pill(ui, "*IMAGE", &images.len().to_string());
                    self.metric_pill(ui, "STATS", if has_stats_scene { "Yes" } else { "No" });
                });
                ui.add_space(8.0);

                ui.columns(2, |cols| {
                    // Left: Embedded *image Preview
                    self.card_frame().show(&mut cols[0], |ui| {
                        ui.label(
                            egui::RichText::new(format!(
                                "Title: {}   Author: {}",
                                if title.is_empty() { "(none)" } else { &title },
                                if author.is_empty() { "(none)" } else { &author }
                            ))
                            .strong(),
                        );
                        ui.separator();
                        if images.is_empty() {
                            ui.label(
                                egui::RichText::new(
                                    "Text-only ChoiceScript v2 pack (no *image table attached).",
                                )
                                .color(self.muted_color()),
                            );
                        } else {
                            ui.horizontal(|ui| {
                                if ui.button("Prev Image").clicked() {
                                    self.v2_img_idx = if self.v2_img_idx == 0 {
                                        images.len() - 1
                                    } else {
                                        self.v2_img_idx - 1
                                    };
                                    self.refresh_preview_texture(ctx);
                                }
                                if ui.button("Next Image").clicked() {
                                    self.v2_img_idx = (self.v2_img_idx + 1) % images.len();
                                    self.refresh_preview_texture(ctx);
                                }
                            });
                            ui.label(
                                egui::RichText::new(&self.preview_label)
                                    .size(11.5)
                                    .color(self.muted_color()),
                            );
                            ui.add_space(4.0);
                            if let Some(tex) = &self.preview_tex {
                                let avail = ui.available_width().max(200.0);
                                let sz = tex.size_vec2();
                                let scale = (avail / sz.x).min(260.0 / sz.y).min(1.5);
                                egui::Frame::none()
                                    .stroke(egui::Stroke::new(1.5_f32, egui::Color32::from_rgb(55, 58, 64)))
                                    .show(ui, |ui| {
                                        ui.image((tex.id(), sz * scale));
                                    });
                            }
                        }
                    });

                    // Right: Scene table
                    self.card_frame().show(&mut cols[1], |ui| {
                        ui.label(
                            egui::RichText::new(format!("Scenes ({})", scenes.len()))
                                .strong()
                                .size(13.0),
                        );
                        ui.separator();
                        egui::ScrollArea::vertical()
                            .id_salt("v2_scenes_scroll")
                            .max_height(320.0)
                            .show(ui, |ui| {
                                for (i, sc) in scenes.iter().enumerate() {
                                    ui.label(
                                        egui::RichText::new(format!(
                                            "{:>3}. {:<24} pc={:<6} labels={}",
                                            i, sc.name, sc.entry_pc, sc.label_count
                                        ))
                                        .monospace()
                                        .size(11.5),
                                    );
                                }
                            });
                    });
                });
            }
        }
    }
}

impl eframe::App for StudioApp {
    fn update(&mut self, ctx: &egui::Context, _frame: &mut eframe::Frame) {
        self.poll_channels(ctx);
        self.handle_dropped_files(ctx);
        self.render_sidebar(ctx);

        egui::CentralPanel::default().show(ctx, |ui| {
            egui::ScrollArea::vertical()
                .id_salt("main_panel_scroll")
                .show(ui, |ui| match self.active_tab {
                    AppTab::Convert => self.render_convert_tab(ctx, ui),
                    AppTab::Inspect => self.render_inspect_tab(ctx, ui),
                });
        });
    }
}
