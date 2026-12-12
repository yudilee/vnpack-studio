mod runner;
mod ui;
mod vnpack;

use eframe::egui;
use std::env;
use std::path::PathBuf;
use ui::{AppTab, StudioApp};

fn main() -> eframe::Result<()> {
    let mut initial_open: Option<PathBuf> = None;
    let mut initial_tab: Option<AppTab> = None;

    let mut args = env::args().skip(1);
    while let Some(arg) = args.next() {
        match arg.as_str() {
            "--open" => {
                if let Some(p) = args.next() {
                    initial_open = Some(PathBuf::from(p));
                }
            }
            "--tab" => {
                if let Some(t) = args.next() {
                    initial_tab = match t.as_str() {
                        "inspect" => Some(AppTab::Inspect),
                        "convert" => Some(AppTab::Convert),
                        _ => None,
                    };
                }
            }
            other if !other.starts_with('-') && initial_open.is_none() => {
                initial_open = Some(PathBuf::from(other));
            }
            _ => {}
        }
    }

    let options = eframe::NativeOptions {
        viewport: egui::ViewportBuilder::default()
            .with_inner_size([1160.0, 760.0])
            .with_min_inner_size([900.0, 620.0])
            .with_title("VNPack Studio — Xteink X3 / X4"),
        ..Default::default()
    };

    eframe::run_native(
        "VNPack Studio",
        options,
        Box::new(move |cc| Ok(Box::new(StudioApp::new(cc, initial_open, initial_tab)))),
    )
}
