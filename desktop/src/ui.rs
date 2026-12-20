use std::cell::RefCell;
use std::rc::Rc;
use std::time::{Duration, Instant};

use eframe::egui::{
    self, Align, Button, Color32, ColorImage, Context, Event, Frame, Id, Image, Label, Layout,
    Margin, Rect, Response, RichText, Stroke, TextureHandle, TextureOptions, Ui, ViewportCommand,
    accesskit, vec2,
};
use qrcode::{Color, QrCode};

use crate::bridge::{Bridge, Command, Snapshot};

#[path = "i18n.rs"]
mod i18n;
use i18n::Text;

const TITLE: &str = "Mobile Slicer Helper";
const BACKGROUND: Color32 = Color32::from_rgb(12, 22, 32);
const SURFACE: Color32 = Color32::from_rgb(19, 34, 47);
const STATUS_SURFACE: Color32 = Color32::from_rgb(20, 45, 54);
const BORDER: Color32 = Color32::from_rgb(48, 69, 84);
const INK: Color32 = Color32::from_rgb(233, 244, 249);
const MUTED: Color32 = Color32::from_rgb(174, 193, 205);
const TEAL: Color32 = Color32::from_rgb(104, 230, 205);
const WARNING: Color32 = Color32::from_rgb(250, 188, 152);
const QR_BORDER: usize = 4;
const REFRESH: Duration = Duration::from_millis(150);
const TEST_LIMIT: Duration = Duration::from_secs(20);
const ARTWORK: &[u8] = include_bytes!("../../resources/desktop/helper.png");

pub fn run(bridge: Bridge, background: bool, ui_test: bool) -> Result<(), String> {
    let artwork = image::load_from_memory_with_format(ARTWORK, image::ImageFormat::Png)
        .map_err(|_| "Could not load the helper artwork.")?
        .resize_exact(128, 128, image::imageops::FilterType::Lanczos3)
        .into_rgba8();
    let (width, height) = artwork.dimensions();
    let icon = egui::IconData {
        rgba: artwork.into_raw(),
        width,
        height,
    };
    let artwork = ColorImage::from_rgba_unmultiplied([width as usize, height as usize], &icon.rgba);
    let options = eframe::NativeOptions {
        viewport: egui::ViewportBuilder::default()
            .with_app_id("mobile-slicer-helper")
            .with_inner_size([776.0, 620.0])
            .with_min_inner_size([424.0, 360.0])
            .with_icon(icon),
        centered: true,
        persist_window: false,
        ..Default::default()
    };
    let result = Rc::new(RefCell::new(if ui_test {
        Err("The helper closed before the UI test finished.".into())
    } else {
        Ok(())
    }));
    let app_result = Rc::clone(&result);
    eframe::run_native(
        TITLE,
        options,
        Box::new(move |creation| {
            let ctx = &creation.egui_ctx;
            configure_style(ctx);
            let artwork = ctx.load_texture("helper-artwork", artwork, TextureOptions::LINEAR);
            Ok(Box::new(Helper {
                bridge,
                artwork,
                text: if ui_test {
                    Text::for_ui_test()
                } else {
                    Text::system()
                },
                snapshot: None,
                pairing: false,
                selected_request: None,
                selected_device: None,
                selected_address: None,
                qr: None,
                pending: None,
                notice: None,
                offline: false,
                stopping: false,
                minimize_on_start: background && !ui_test,
                result: app_result,
                smoke: ui_test.then(SmokeTest::new),
            }))
        }),
    )
    .map_err(|error| error.to_string())?;
    result.replace(Ok(()))
}

fn configure_style(ctx: &Context) {
    ctx.set_theme(egui::Theme::Dark);
    ctx.style_mut_of(egui::Theme::Dark, |style| {
        style.spacing.item_spacing = vec2(10.0, 8.0);
        style.spacing.interact_size = vec2(44.0, 36.0);
        style.spacing.button_padding = vec2(12.0, 7.0);
        for (text_style, size) in [
            (egui::TextStyle::Heading, 28.0),
            (egui::TextStyle::Body, 16.0),
            (egui::TextStyle::Button, 15.0),
            (egui::TextStyle::Small, 14.0),
            (egui::TextStyle::Monospace, 18.0),
        ] {
            style.text_styles.get_mut(&text_style).unwrap().size = size;
        }
        let visuals = &mut style.visuals;
        visuals.panel_fill = BACKGROUND;
        visuals.window_fill = SURFACE;
        visuals.override_text_color = Some(INK);
        visuals.hyperlink_color = TEAL;
        visuals.warn_fg_color = WARNING;
        visuals.selection.bg_fill = Color32::from_rgb(32, 87, 87);
        visuals.selection.stroke = Stroke::new(1.0, INK);
        visuals.widgets.noninteractive.bg_stroke = Stroke::new(1.0, BORDER);
        visuals.widgets.inactive.bg_fill = Color32::from_rgb(29, 48, 62);
        visuals.widgets.inactive.weak_bg_fill = visuals.widgets.inactive.bg_fill;
        visuals.widgets.inactive.bg_stroke = Stroke::new(1.0, BORDER);
        visuals.widgets.hovered.bg_fill = Color32::from_rgb(42, 66, 83);
        visuals.widgets.hovered.weak_bg_fill = visuals.widgets.hovered.bg_fill;
        visuals.widgets.hovered.bg_stroke = Stroke::new(1.0, TEAL);
        visuals.widgets.active.bg_fill = Color32::from_rgb(42, 79, 87);
        visuals.widgets.active.weak_bg_fill = visuals.widgets.active.bg_fill;
        visuals.widgets.active.bg_stroke = Stroke::new(2.0, TEAL);
        visuals.widgets.open.bg_fill = visuals.widgets.active.bg_fill;
        visuals.widgets.open.weak_bg_fill = visuals.widgets.open.bg_fill;
        for visuals in [
            &mut visuals.widgets.inactive,
            &mut visuals.widgets.hovered,
            &mut visuals.widgets.active,
            &mut visuals.widgets.open,
        ] {
            visuals.corner_radius = 8.into();
        }
    });
}

struct Helper {
    bridge: Bridge,
    artwork: TextureHandle,
    text: &'static Text,
    snapshot: Option<Snapshot>,
    pairing: bool,
    selected_request: Option<String>,
    selected_device: Option<String>,
    selected_address: Option<String>,
    qr: Option<CachedQr>,
    pending: Option<PendingCommand>,
    notice: Option<&'static str>,
    offline: bool,
    stopping: bool,
    minimize_on_start: bool,
    result: Rc<RefCell<Result<(), String>>>,
    smoke: Option<SmokeTest>,
}

enum Action {
    OpenPairing,
    ClosePairing,
    SelectRequest(String),
    SelectDevice(String),
    SelectAddress(String),
    Run(Command),
    Dismiss,
    Stop,
}

struct PendingCommand {
    command: Command,
    deadline: Instant,
}

impl PendingCommand {
    fn is_reflected_in(&self, snapshot: &Snapshot) -> bool {
        match &self.command {
            Command::Approve(id) | Command::Deny(id) => {
                !snapshot.requests.iter().any(|request| &request.id == id)
            }
            Command::Revoke(id) => !snapshot.devices.iter().any(|device| &device.id == id),
            Command::Login(enabled) => snapshot.login == *enabled,
        }
    }

    fn error_text(&self, text: &Text) -> &'static str {
        match &self.command {
            Command::Login(_) => text.login_error,
            _ => text.save_error,
        }
    }
}

impl eframe::App for Helper {
    fn logic(&mut self, ctx: &Context, _frame: &mut eframe::Frame) {
        if self.stopping {
            return;
        }
        let quit = ctx.input_mut(|input| input.consume_key(egui::Modifiers::COMMAND, egui::Key::Q));
        if quit {
            self.stop(ctx);
            return;
        }
        if ctx.input(|input| input.viewport().close_requested()) {
            ctx.send_viewport_cmd(ViewportCommand::CancelClose);
            ctx.send_viewport_cmd(ViewportCommand::Minimized(true));
            self.close_pairing();
        }
        if !self.offline {
            match self.bridge.snapshot() {
                Ok(Some(snapshot)) => self.replace_snapshot(snapshot),
                Ok(None) => {}
                Err(error) => {
                    if self.smoke.is_some() {
                        self.finish_test(ctx, Err(error));
                        return;
                    }
                    self.offline = true;
                    self.snapshot = None;
                    self.pending = None;
                    self.notice = None;
                    self.close_pairing();
                    *self.result.borrow_mut() = Err(error);
                    ctx.send_viewport_cmd(ViewportCommand::Minimized(false));
                }
            }
        }
        if self
            .pending
            .as_ref()
            .is_some_and(|pending| Instant::now() >= pending.deadline)
        {
            self.notice = self
                .pending
                .take()
                .map(|pending| pending.error_text(self.text));
        }
        if let Some(smoke) = &self.smoke
            && Instant::now() >= smoke.deadline
        {
            self.finish_test(
                ctx,
                Err(format!(
                    "The UI test timed out while {}.",
                    smoke.stage.description()
                )),
            );
            return;
        }
        ctx.request_repaint_after(REFRESH);
    }

    fn ui(&mut self, ui: &mut Ui, _frame: &mut eframe::Frame) {
        let ctx = ui.ctx().clone();
        if std::mem::take(&mut self.minimize_on_start) && !self.offline {
            ctx.send_viewport_cmd(ViewportCommand::Minimized(true));
        }
        if self.pairing
            && ctx.input_mut(|input| input.consume_key(egui::Modifiers::NONE, egui::Key::Escape))
        {
            self.close_pairing();
        }
        self.update_qr(&ctx);
        let mut action = None;
        let mut observed = VisibleWidgets::default();
        egui::CentralPanel::default()
            .frame(Frame::new().fill(BACKGROUND).inner_margin(Margin::same(24)))
            .show(ui, |ui| {
                egui::ScrollArea::vertical()
                    .id_salt(if self.pairing {
                        "pairing-page"
                    } else {
                        "status-page"
                    })
                    .auto_shrink([false, false])
                    .show(ui, |ui| {
                        // Keep the content readable when the status window is maximized.
                        let width = ui.available_width().min(860.0);
                        ui.vertical_centered(|ui| {
                            ui.with_layout(Layout::top_down(Align::Min), |ui| {
                                ui.set_width(width);
                                self.header(ui);
                                ui.add_space(12.0);
                                if let Some(notice) = self.notice {
                                    card(SURFACE).show(ui, |ui| {
                                        ui.set_min_width(ui.available_width());
                                        ui.label(RichText::new(notice).color(WARNING));
                                        if ui.button(self.text.dismiss).clicked() {
                                            action = Some(Action::Dismiss);
                                        }
                                    });
                                    ui.add_space(8.0);
                                }
                                if self.pairing {
                                    self.pairing_page(ui, &mut action, &mut observed);
                                } else {
                                    self.status_page(ui, &mut action, &mut observed);
                                }
                            });
                        });
                    });
            });
        if let Some(action) = action {
            if let Some(smoke) = &mut self.smoke {
                smoke.handled(&action);
            }
            self.apply(&ctx, action);
            ctx.request_repaint();
        } else if let Some(smoke) = &mut self.smoke
            && let Some(result) = smoke.update(&ctx, &observed)
        {
            self.finish_test(&ctx, result);
        }
    }

    fn raw_input_hook(&mut self, _ctx: &Context, input: &mut egui::RawInput) {
        if let Some(smoke) = &mut self.smoke {
            smoke.inject_activation(input);
        }
    }
}

impl Helper {
    fn replace_snapshot(&mut self, snapshot: Snapshot) {
        if let Some(error) = &snapshot.error {
            self.notice = Some(if error == "login" {
                self.text.login_error
            } else {
                self.text.save_error
            });
            self.pending = None;
        }
        if self
            .pending
            .as_ref()
            .is_some_and(|pending| pending.is_reflected_in(&snapshot))
        {
            self.pending = None;
        }
        self.selected_request = self
            .selected_request
            .take()
            .filter(|id| snapshot.requests.iter().any(|request| &request.id == id));
        self.selected_device = self
            .selected_device
            .take()
            .filter(|id| snapshot.devices.iter().any(|device| &device.id == id));
        self.snapshot = Some(snapshot);
    }

    fn header(&self, ui: &mut Ui) {
        ui.horizontal(|ui| {
            ui.add(
                Image::new(&self.artwork)
                    .fit_to_exact_size(vec2(56.0, 56.0))
                    .corner_radius(13),
            );
            ui.add_space(4.0);
            ui.vertical(|ui| {
                ui.heading(RichText::new(TITLE).strong());
                if let Some(snapshot) = &self.snapshot
                    && snapshot.name != TITLE
                    && !snapshot.name.is_empty()
                {
                    ui.label(RichText::new(&snapshot.name).color(MUTED));
                }
            });
        });
    }

    fn status_page(&self, ui: &mut Ui, action: &mut Option<Action>, observed: &mut VisibleWidgets) {
        card(STATUS_SURFACE).show(ui, |ui| {
            ui.set_min_width(ui.available_width());
            let progress = self
                .snapshot
                .as_ref()
                .and_then(|snapshot| snapshot.progress);
            let (label, color) = if self.offline {
                (self.text.unavailable.into(), WARNING)
            } else if let Some(progress) = progress {
                (
                    self.text
                        .slicing
                        .replace("{progress}", &progress.to_string()),
                    TEAL,
                )
            } else if self.snapshot.is_some() {
                (self.text.ready.into(), TEAL)
            } else {
                (self.text.starting.into(), MUTED)
            };
            ui.horizontal(|ui| {
                let (dot, _) = ui.allocate_exact_size(vec2(12.0, 12.0), egui::Sense::hover());
                ui.painter().circle_filled(dot.center(), 4.0, color);
                heading(ui, &label);
            });
            if let Some(value) = progress {
                ui.add(
                    egui::ProgressBar::new(f32::from(value) / 100.0)
                        .desired_height(8.0)
                        .fill(TEAL),
                );
            }
            if self.offline {
                ui.label(RichText::new(self.text.startup_error).color(WARNING));
            } else if let Some(snapshot) = &self.snapshot {
                if snapshot.endpoints.is_empty() {
                    ui.label(RichText::new(self.text.offline).color(MUTED));
                } else if !snapshot.advertised {
                    ui.label(RichText::new(self.text.discovery).color(MUTED));
                }
            }
            ui.add_space(4.0);
            let count = self
                .snapshot
                .as_ref()
                .map_or(0, |snapshot| snapshot.requests.len());
            let label = if count > 0 {
                format!("{} ({count})", self.text.connect)
            } else {
                self.text.connect.to_owned()
            };
            let connect = accent_button(ui, &label, self.snapshot.is_some());
            observed.connect = visible_target(ui, &connect);
            if connect.clicked() {
                *action = Some(Action::OpenPairing);
            }
        });
        ui.add_space(8.0);
        card(SURFACE).show(ui, |ui| {
            ui.set_min_width(ui.available_width());
            heading(ui, self.text.devices);
            if let Some(snapshot) = &self.snapshot {
                if snapshot.devices.is_empty() {
                    ui.label(RichText::new(self.text.no_devices).color(MUTED));
                    observed.devices_empty = true;
                }
                for device in &snapshot.devices {
                    let selected = self.selected_device.as_ref() == Some(&device.id);
                    let when = self.text.paired_on.replace("{date}", &device.paired_at);
                    let row = ui
                        .push_id(&device.id, |ui| {
                            ui.add_sized(
                                [ui.available_width(), 40.0],
                                Button::new(format!("{}   ·   {when}", device.address))
                                    .wrap()
                                    .selected(selected),
                            )
                        })
                        .inner;
                    observed.device = visible_target(ui, &row);
                    if row.clicked() {
                        *action = Some(Action::SelectDevice(device.id.clone()));
                    }
                }
                if !snapshot.devices.is_empty() {
                    let remove = ui.add_enabled(
                        self.pending.is_none() && self.selected_device.is_some(),
                        Button::new(self.text.remove),
                    );
                    observed.remove = visible_target(ui, &remove);
                    if remove.clicked()
                        && let Some(id) = &self.selected_device
                    {
                        *action = Some(Action::Run(Command::Revoke(id.clone())));
                    }
                }
            }
        });
        ui.add_space(8.0);
        card(SURFACE).show(ui, |ui| {
            ui.set_min_width(ui.available_width());
            if let Some(snapshot) = &self.snapshot
                && snapshot.login_available
                && self.smoke.is_none()
            {
                let mut enabled = match &self.pending {
                    Some(PendingCommand {
                        command: Command::Login(value),
                        ..
                    }) => *value,
                    _ => snapshot.login,
                };
                if ui
                    .add_enabled(
                        self.pending.is_none(),
                        egui::Checkbox::new(&mut enabled, self.text.login),
                    )
                    .changed()
                {
                    *action = Some(Action::Run(Command::Login(enabled)));
                }
                ui.separator();
            }
            ui.label(RichText::new(self.text.close_note).color(MUTED));
            if ui
                .button(RichText::new(self.text.stop).color(WARNING))
                .clicked()
            {
                *action = Some(Action::Stop);
            }
        });
    }

    fn pairing_page(
        &self,
        ui: &mut Ui,
        action: &mut Option<Action>,
        observed: &mut VisibleWidgets,
    ) {
        let Some(snapshot) = &self.snapshot else {
            return;
        };
        let back = ui.button(self.text.back);
        observed.back = visible_target(ui, &back);
        if back.clicked() {
            *action = Some(Action::ClosePairing);
        }
        ui.add_space(2.0);
        ui.heading(RichText::new(self.text.connect).size(24.0).strong());
        ui.add_space(8.0);
        let requests = |ui: &mut Ui, action: &mut Option<Action>, observed: &mut VisibleWidgets| {
            card(SURFACE).show(ui, |ui| {
                ui.set_min_width(ui.available_width());
                heading(ui, self.text.requests);
                if snapshot.requests.is_empty() {
                    ui.label(RichText::new(self.text.waiting).color(MUTED));
                    return;
                }
                ui.label(RichText::new(self.text.match_code).color(MUTED));
                for request in &snapshot.requests {
                    let selected = self.selected_request.as_ref() == Some(&request.id);
                    let label = format!(
                        "{} {}   ·   {}",
                        self.text.code, request.code, request.address
                    );
                    let row = ui
                        .push_id(&request.id, |ui| {
                            ui.add_sized(
                                [ui.available_width(), 44.0],
                                Button::new(RichText::new(label).monospace().strong())
                                    .wrap()
                                    .selected(selected),
                            )
                        })
                        .inner;
                    if request.code.len() == 6
                        && request.code.bytes().all(|byte| byte.is_ascii_digit())
                    {
                        observed.request = visible_target(ui, &row);
                    }
                    if row.clicked() {
                        *action = Some(Action::SelectRequest(request.id.clone()));
                    }
                }
                let confirmed_selection = self
                    .selected_request
                    .as_ref()
                    .filter(|_| self.pending.is_none());
                ui.horizontal_wrapped(|ui| {
                    let approve =
                        accent_button(ui, self.text.approve, confirmed_selection.is_some());
                    observed.approve = visible_target(ui, &approve);
                    if approve.clicked()
                        && let Some(id) = confirmed_selection
                    {
                        *action = Some(Action::Run(Command::Approve(id.clone())));
                    }
                    let deny =
                        ui.add_enabled(confirmed_selection.is_some(), Button::new(self.text.deny));
                    if deny.clicked()
                        && let Some(id) = confirmed_selection
                    {
                        *action = Some(Action::Run(Command::Deny(id.clone())));
                    }
                });
            });
        };
        let qr_code = |ui: &mut Ui, action: &mut Option<Action>, observed: &mut VisibleWidgets| {
            card(SURFACE).show(ui, |ui| {
                ui.set_min_width(ui.available_width());
                heading(ui, self.text.qr_title);
                if snapshot.endpoints.is_empty() {
                    ui.label(RichText::new(self.text.offline).color(MUTED));
                    return;
                }
                ui.label(RichText::new(self.text.scan).color(MUTED));
                if snapshot.endpoints.len() > 1 {
                    let address = self
                        .selected_address
                        .as_deref()
                        .unwrap_or(&snapshot.endpoints[0].address);
                    egui::ComboBox::from_label(self.text.address)
                        .selected_text(address)
                        .show_ui(ui, |ui| {
                            for endpoint in &snapshot.endpoints {
                                if ui
                                    .selectable_label(
                                        endpoint.address == address,
                                        &endpoint.address,
                                    )
                                    .clicked()
                                {
                                    *action = Some(Action::SelectAddress(endpoint.address.clone()));
                                }
                            }
                        });
                }
                if let Some(qr) = &self.qr
                    && let Some(texture) = &qr.texture
                {
                    let size = ui.available_width().min(226.0);
                    ui.add_space(3.0);
                    let response = ui
                        .vertical_centered(|ui| {
                            ui.add(
                                Image::new(texture)
                                    .fit_to_exact_size(vec2(size, size))
                                    .alt_text(self.text.qr_title),
                            )
                        })
                        .inner;
                    if ui.clip_rect().contains_rect(response.rect) {
                        observed.qr = Some(QrProbe {
                            rect: response.rect,
                            modules: qr.modules,
                        });
                    }
                } else {
                    ui.label(RichText::new(self.text.qr_error).color(WARNING));
                }
            });
        };
        if ui.available_width() >= 660.0 {
            ui.columns(2, |columns| {
                requests(&mut columns[0], action, observed);
                qr_code(&mut columns[1], action, observed);
            });
        } else {
            requests(ui, action, observed);
            ui.add_space(8.0);
            qr_code(ui, action, observed);
        }
    }

    fn apply(&mut self, ctx: &Context, action: Action) {
        match action {
            Action::OpenPairing => self.pairing = true,
            Action::ClosePairing => self.close_pairing(),
            Action::SelectRequest(id) => self.selected_request = Some(id),
            Action::SelectDevice(id) => self.selected_device = Some(id),
            Action::SelectAddress(address) => self.selected_address = Some(address),
            Action::Run(command) => {
                let pending = PendingCommand {
                    command,
                    deadline: Instant::now() + Duration::from_secs(8),
                };
                self.notice = None;
                match self.bridge.send(pending.command.clone()) {
                    Ok(()) => self.pending = Some(pending),
                    Err(error) if self.smoke.is_some() => self.finish_test(ctx, Err(error)),
                    Err(_) => self.notice = Some(pending.error_text(self.text)),
                }
            }
            Action::Dismiss => self.notice = None,
            Action::Stop => self.stop(ctx),
        }
    }

    fn close_pairing(&mut self) {
        self.pairing = false;
        self.qr = None;
        self.selected_request = None;
        self.selected_address = None;
    }

    fn update_qr(&mut self, ctx: &Context) {
        if !self.pairing {
            return;
        }
        let Some(snapshot) = &self.snapshot else {
            return;
        };
        let endpoint = snapshot
            .endpoints
            .iter()
            .find(|endpoint| Some(&endpoint.address) == self.selected_address.as_ref())
            .or_else(|| snapshot.endpoints.first());
        let Some(endpoint) = endpoint else {
            self.selected_address = None;
            self.qr = None;
            return;
        };
        if self.selected_address.as_ref() != Some(&endpoint.address) {
            self.selected_address = Some(endpoint.address.clone());
        }
        if self.qr.as_ref().is_some_and(|qr| qr.uri == endpoint.uri) {
            return;
        }
        let code = qr_image(&endpoint.uri).ok();
        let modules = code.as_ref().map_or(0, |image| image.size[0]);
        let texture =
            code.map(|image| ctx.load_texture("pairing-code", image, TextureOptions::NEAREST));
        self.qr = Some(CachedQr {
            uri: endpoint.uri.clone(),
            modules,
            texture,
        });
    }

    fn stop(&mut self, ctx: &Context) {
        self.stopping = true;
        ctx.send_viewport_cmd(ViewportCommand::Close);
    }

    fn finish_test(&mut self, ctx: &Context, result: Result<(), String>) {
        self.smoke = None;
        *self.result.borrow_mut() = result;
        self.stop(ctx);
    }
}

fn card(color: Color32) -> Frame {
    Frame::new()
        .fill(color)
        .inner_margin(18)
        .corner_radius(14)
        .stroke(Stroke::new(1.0, BORDER))
}

fn heading(ui: &mut Ui, text: &str) {
    ui.add(Label::new(RichText::new(text).size(20.0).strong()).wrap());
}

fn accent_button(ui: &mut Ui, text: &str, enabled: bool) -> Response {
    ui.scope(|ui| {
        if enabled {
            let widgets = &mut ui.visuals_mut().widgets;
            widgets.inactive.weak_bg_fill = TEAL;
            widgets.inactive.bg_stroke = Stroke::new(1.0, TEAL);
            widgets.hovered.weak_bg_fill = Color32::from_rgb(153, 245, 227);
            widgets.hovered.bg_stroke = Stroke::new(1.0, Color32::WHITE);
            widgets.active.weak_bg_fill = Color32::from_rgb(82, 200, 178);
            widgets.active.bg_stroke = Stroke::new(2.0, Color32::WHITE);
        }
        let label = RichText::new(text).strong();
        let label = if enabled {
            label.color(BACKGROUND)
        } else {
            label
        };
        ui.add_enabled(enabled, Button::new(label).wrap().min_size(vec2(0.0, 40.0)))
    })
    .inner
}

struct CachedQr {
    uri: String,
    modules: usize,
    texture: Option<TextureHandle>,
}

fn qr_image(uri: &str) -> Result<ColorImage, qrcode::types::QrError> {
    let code = QrCode::new(uri.as_bytes())?;
    let side = code.width() + 2 * QR_BORDER;
    let mut image = ColorImage::filled([side, side], Color32::WHITE);
    for (index, module) in code.to_colors().iter().enumerate() {
        if *module == Color::Dark {
            let (x, y) = (index % code.width(), index / code.width());
            image[(x + QR_BORDER, y + QR_BORDER)] = Color32::BLACK;
        }
    }
    Ok(image)
}

fn visible_target(ui: &Ui, response: &Response) -> Option<Id> {
    (response.enabled() && ui.clip_rect().contains(response.rect.center())).then_some(response.id)
}

#[derive(Default)]
struct VisibleWidgets {
    connect: Option<Id>,
    request: Option<Id>,
    approve: Option<Id>,
    back: Option<Id>,
    device: Option<Id>,
    remove: Option<Id>,
    devices_empty: bool,
    qr: Option<QrProbe>,
}

#[derive(Clone, Copy)]
struct QrProbe {
    rect: Rect,
    modules: usize,
}

impl QrProbe {
    fn appears_in(self, image: &ColorImage, pixels_per_point: f32) -> bool {
        // Check the quiet zone and two bars of the top-left finder pattern in the framebuffer.
        [(1, 1, true), (4, 4, false), (5, 5, true), (7, 7, false)]
            .into_iter()
            .all(|(x, y, light)| {
                let module = self.rect.width() / self.modules as f32;
                let point =
                    self.rect.min + vec2((x as f32 + 0.5) * module, (y as f32 + 0.5) * module);
                let [x, y] = (point * pixels_per_point).into();
                let (x, y) = (x as usize, y as usize);
                x < image.width()
                    && y < image.height()
                    && if light {
                        image[(x, y)].r() >= 230
                    } else {
                        image[(x, y)].r() <= 25
                    }
            })
    }
}

struct SmokeTest {
    deadline: Instant,
    stage: SmokeStage,
    activation: Option<Id>,
}

#[derive(Clone, Copy)]
enum SmokeStage {
    OpenPairing,
    RenderQr,
    CheckQr(QrProbe, f32),
    SelectRequest,
    Approve,
    OpenStatus,
    WaitForDevice,
    Revoke,
    VerifyRemoval,
}

impl SmokeStage {
    fn description(self) -> &'static str {
        match self {
            Self::OpenPairing => "opening the pairing view",
            Self::RenderQr => "rendering the pairing QR code",
            Self::CheckQr(..) => "reading the pairing QR code framebuffer",
            Self::SelectRequest => "selecting the displayed pairing request",
            Self::Approve => "confirming the displayed pairing code",
            Self::OpenStatus => "returning to the status view",
            Self::WaitForDevice => "waiting for the paired device",
            Self::Revoke => "removing the paired device",
            Self::VerifyRemoval => "checking that the paired device was removed",
        }
    }
}

impl SmokeTest {
    fn new() -> Self {
        Self {
            deadline: Instant::now() + TEST_LIMIT,
            stage: SmokeStage::OpenPairing,
            activation: None,
        }
    }

    fn inject_activation(&mut self, input: &mut egui::RawInput) {
        if let Some(id) = self.activation.take() {
            // Activate the rendered widget without depending on pointer or window focus.
            input
                .events
                .push(Event::AccessKitActionRequest(accesskit::ActionRequest {
                    action: accesskit::Action::Click,
                    target_tree: accesskit::TreeId::ROOT,
                    target_node: id.accesskit_id(),
                    data: None,
                }));
        }
    }

    fn handled(&mut self, action: &Action) {
        self.stage = match (self.stage, action) {
            (SmokeStage::OpenPairing, Action::OpenPairing) => SmokeStage::RenderQr,
            (SmokeStage::SelectRequest, Action::SelectRequest(_)) => SmokeStage::Approve,
            (SmokeStage::Approve, Action::Run(Command::Approve(_))) => SmokeStage::OpenStatus,
            (SmokeStage::OpenStatus, Action::ClosePairing) => SmokeStage::WaitForDevice,
            (SmokeStage::WaitForDevice, Action::SelectDevice(_)) => SmokeStage::Revoke,
            (SmokeStage::Revoke, Action::Run(Command::Revoke(_))) => SmokeStage::VerifyRemoval,
            (stage, _) => stage,
        };
    }

    fn update(&mut self, ctx: &Context, observed: &VisibleWidgets) -> Option<Result<(), String>> {
        if self.activation.is_some() {
            ctx.request_repaint();
            return None;
        }
        match self.stage {
            SmokeStage::OpenPairing => self.activate(ctx, observed.connect),
            SmokeStage::RenderQr => {
                if let Some(probe) = observed.qr
                    && observed.request.is_some()
                {
                    self.stage = SmokeStage::CheckQr(probe, ctx.pixels_per_point());
                    ctx.send_viewport_cmd(ViewportCommand::Screenshot(egui::UserData::default()));
                    ctx.request_repaint();
                }
            }
            SmokeStage::CheckQr(probe, scale) => {
                let qr_visible = ctx.input(|input| {
                    input.events.iter().find_map(|event| match event {
                        Event::Screenshot { image, .. } => Some(probe.appears_in(image, scale)),
                        _ => None,
                    })
                });
                match qr_visible {
                    Some(true) => {
                        self.stage = SmokeStage::SelectRequest;
                        self.activate(ctx, observed.request);
                    }
                    Some(false) => {
                        return Some(Err(
                            "The pairing QR code was missing from the rendered frame.".into(),
                        ));
                    }
                    None => {}
                }
            }
            SmokeStage::SelectRequest => self.activate(ctx, observed.request),
            SmokeStage::Approve => self.activate(ctx, observed.approve),
            SmokeStage::OpenStatus => self.activate(ctx, observed.back),
            SmokeStage::WaitForDevice => self.activate(ctx, observed.device),
            SmokeStage::Revoke => self.activate(ctx, observed.remove),
            SmokeStage::VerifyRemoval => {
                if observed.devices_empty {
                    return Some(Ok(()));
                }
            }
        }
        None
    }

    fn activate(&mut self, ctx: &Context, target: Option<Id>) {
        if target.is_some() {
            self.activation = target;
            ctx.request_repaint();
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn pairing_qr_has_a_four_module_quiet_zone() {
        let qr = qr_image("mobileslicer://pair?host=192.0.2.1").unwrap();
        for x in 0..qr.width() {
            assert!((0..QR_BORDER).all(|y| qr[(x, y)] == Color32::WHITE));
            assert!((qr.height() - QR_BORDER..qr.height()).all(|y| qr[(x, y)] == Color32::WHITE));
        }
        for y in 0..qr.height() {
            assert!((0..QR_BORDER).all(|x| qr[(x, y)] == Color32::WHITE));
            assert!((qr.width() - QR_BORDER..qr.width()).all(|x| qr[(x, y)] == Color32::WHITE));
        }
        assert_eq!(qr[(QR_BORDER, QR_BORDER)], Color32::BLACK);
    }

    #[test]
    fn smoke_retries_an_unhandled_activation_and_selects_an_unfocused_widget() {
        let ctx = Context::default();
        let mut smoke = SmokeTest::new();
        smoke.stage = SmokeStage::SelectRequest;
        smoke.update(
            &ctx,
            &VisibleWidgets {
                request: Some(Id::new("absent-request")),
                ..Default::default()
            },
        );
        smoke.inject_activation(&mut egui::RawInput::default());
        assert!(matches!(smoke.stage, SmokeStage::SelectRequest));

        let mut observed = VisibleWidgets::default();
        let _ = ctx.run_ui(egui::RawInput::default(), |ui| {
            let request = ui.button("Code 012345");
            observed.request = visible_target(ui, &request);
        });
        smoke.update(&ctx, &observed);
        let mut input = egui::RawInput {
            focused: false,
            events: vec![Event::PointerGone],
            ..Default::default()
        };
        smoke.inject_activation(&mut input);
        let _ = ctx.run_ui(input, |ui| {
            ui.add_space(60.0);
            if ui.button("Code 012345").clicked() {
                smoke.handled(&Action::SelectRequest("fixture".into()));
            }
        });
        assert!(matches!(smoke.stage, SmokeStage::Approve));
    }
}
