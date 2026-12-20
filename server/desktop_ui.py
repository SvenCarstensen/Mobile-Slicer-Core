"""Desktop status and local pairing controls."""

from datetime import datetime
import locale
import os
import queue
import signal
import sys
import threading
import tkinter as tk
from tkinter import messagebox, ttk

from PIL import Image, ImageDraw, ImageTk
import qrcode

TITLE = "Mobile Slicer Helper"
UI_TEST_ADDRESSES = ("192.0.2.1", "198.51.100.1")  # Display-only documentation addresses.

STRINGS = {
    "en": {
        "starting": "Starting the slicing engine…",
        "ready": "Ready to connect",
        "slicing": "Slicing · {progress}%",
        "connect": "Connect iPad",
        "requests": "Connect iPad ({count})",
        "devices": "Connected devices",
        "address": "Address",
        "paired_at": "Paired on",
        "remove": "Remove device",
        "close_note": "Closing this window keeps the helper running.",
        "stop": "Stop helper and exit",
        "show": "Show status",
        "match": "Select the request with the code shown on your iPad.",
        "waiting": "Open Mobile Slicer on your iPad and select this computer.",
        "code": "Code",
        "approve": "Confirm matching code",
        "deny": "Deny request",
        "scan": "If this computer is missing from the list on your iPad, scan this QR code.",
        "offline": "Join the same local network as your iPad and allow local network access if asked.",
        "discovery": "Automatic discovery is unavailable. Use the QR code in Connect iPad.",
        "startup_error": "The helper could not start. If it is already running, open its status window. Otherwise, check the installation and try again.",
        "save_error": "Could not save your change. Check that the helper can write to its settings and try again.",
        "login": "Start at login",
        "login_error": "Could not change the startup setting. Check your system settings and try again.",
    },
    "de": {
        "starting": "Slicer-Engine wird gestartet …",
        "ready": "Bereit zum Verbinden",
        "slicing": "Slicing läuft · {progress} %",
        "connect": "iPad verbinden",
        "requests": "iPad verbinden ({count})",
        "devices": "Verbundene Geräte",
        "address": "Adresse",
        "paired_at": "Gekoppelt am",
        "remove": "Gerät entfernen",
        "close_note": "Beim Schließen dieses Fensters läuft der Helfer weiter.",
        "stop": "Helfer stoppen und beenden",
        "show": "Status anzeigen",
        "match": "Wähle die Anfrage mit dem Code aus, der auf deinem iPad angezeigt wird.",
        "waiting": "Öffne Mobile Slicer auf deinem iPad und wähle diesen Computer aus.",
        "code": "Code",
        "approve": "Übereinstimmenden Code bestätigen",
        "deny": "Anfrage ablehnen",
        "scan": "Wenn dieser Computer auf deinem iPad fehlt, scanne diesen QR-Code.",
        "offline": "Verbinde beide Geräte mit demselben lokalen Netzwerk und erlaube den Netzwerkzugriff, wenn du danach gefragt wirst.",
        "discovery": "Die automatische Suche ist nicht verfügbar. Verwende den QR-Code unter „iPad verbinden“.",
        "startup_error": "Der Helfer konnte nicht starten. Wenn er bereits läuft, öffne das Statusfenster. Andernfalls prüfe die Installation und versuche es erneut.",
        "save_error": "Die Änderung konnte nicht gespeichert werden. Prüfe, ob der Helfer seine Einstellungen speichern kann, und versuche es erneut.",
        "login": "Bei der Anmeldung starten",
        "login_error": "Die Starteinstellung konnte nicht geändert werden. Prüfe die Systemeinstellungen und versuche es erneut.",
    },
    "fr": {
        "starting": "Démarrage du moteur de tranchage…",
        "ready": "Prêt pour la connexion",
        "slicing": "Tranchage · {progress} %",
        "connect": "Connecter un iPad",
        "requests": "Connecter un iPad ({count})",
        "devices": "Appareils connectés",
        "address": "Adresse",
        "paired_at": "Associé le",
        "remove": "Supprimer l’appareil",
        "close_note": "L’assistant continue de fonctionner après la fermeture de cette fenêtre.",
        "stop": "Arrêter et quitter l’assistant",
        "show": "Afficher l’état",
        "match": "Sélectionnez la demande dont le code s’affiche sur votre iPad.",
        "waiting": "Ouvrez Mobile Slicer sur votre iPad et sélectionnez cet ordinateur.",
        "code": "Code",
        "approve": "Confirmer le code correspondant",
        "deny": "Refuser la demande",
        "scan": "Si cet ordinateur ne figure pas sur votre iPad, scannez ce code QR.",
        "offline": "Connectez les deux appareils au même réseau local et autorisez son accès si nécessaire.",
        "discovery": "La détection automatique est indisponible. Utilisez le code QR dans « Connecter un iPad ».",
        "startup_error": "L’assistant n’a pas pu démarrer. S’il fonctionne déjà, ouvrez la fenêtre d’état. Sinon, vérifiez l’installation et réessayez.",
        "save_error": "Impossible d’enregistrer la modification. Vérifiez que l’assistant peut écrire ses réglages et réessayez.",
        "login": "Lancer à l’ouverture de session",
        "login_error": "Impossible de modifier le lancement automatique. Vérifiez vos réglages système et réessayez.",
    },
    "es": {
        "starting": "Iniciando el motor de laminado…",
        "ready": "Listo para conectar",
        "slicing": "Laminando · {progress} %",
        "connect": "Conectar iPad",
        "requests": "Conectar iPad ({count})",
        "devices": "Dispositivos conectados",
        "address": "Dirección",
        "paired_at": "Enlazado el",
        "remove": "Eliminar dispositivo",
        "close_note": "Al cerrar esta ventana, el asistente sigue funcionando.",
        "stop": "Detener y cerrar el asistente",
        "show": "Mostrar estado",
        "match": "Selecciona la solicitud con el código que aparece en tu iPad.",
        "waiting": "Abre Mobile Slicer en tu iPad y selecciona este ordenador.",
        "code": "Código",
        "approve": "Confirmar que el código coincide",
        "deny": "Rechazar solicitud",
        "scan": "Si este ordenador no aparece en tu iPad, escanea este código QR.",
        "offline": "Conecta ambos dispositivos a la misma red local y permite el acceso si el sistema te lo pide.",
        "discovery": "La detección automática no está disponible. Usa el código QR de «Conectar iPad».",
        "startup_error": "No se pudo iniciar el asistente. Si ya está en ejecución, abre su ventana de estado. Si no, comprueba la instalación e inténtalo de nuevo.",
        "save_error": "No se pudo guardar el cambio. Comprueba que el asistente puede escribir su configuración e inténtalo de nuevo.",
        "login": "Iniciar al comenzar sesión",
        "login_error": "No se pudo cambiar el inicio automático. Comprueba los ajustes del sistema e inténtalo de nuevo.",
    },
}


def system_strings():
    language = (os.environ.get("LANGUAGE") or os.environ.get("LC_ALL") or os.environ.get("LC_MESSAGES")
                or os.environ.get("LANG"))
    if not language or language in {"C", "C.UTF-8", "POSIX"}:
        if sys.platform == "darwin":
            try:
                from Foundation import NSLocale

                language = next(iter(NSLocale.preferredLanguages()), None)
            except ImportError:
                pass
        elif os.name == "nt":
            import ctypes

            name = ctypes.create_unicode_buffer(85)
            if ctypes.windll.kernel32.GetUserDefaultLocaleName(name, len(name)):
                language = name.value
    return STRINGS.get((language or locale.getlocale()[0] or "en")[:2].lower(), STRINGS["en"])


def tree(parent, keys, strings, height):
    listing = ttk.Treeview(parent, columns=keys, height=height, show="headings", selectmode="browse")
    for key in keys:
        listing.heading(key, text=strings[key])
        listing.column(key, width=170)
    scrollbar = ttk.Scrollbar(parent, orient="vertical", command=listing.yview)
    listing.configure(yscrollcommand=scrollbar.set)
    return listing, scrollbar


def update_list(listing, rows):
    existing = set(listing.get_children())
    for identifier in existing - rows.keys():
        listing.delete(identifier)
    for identifier, values in rows.items():
        if identifier not in existing:
            listing.insert("", "end", iid=identifier, values=values)


class Window:
    def __init__(self, root, start, background, *, ui_test=False):
        self.root = root
        self.start = start
        self.background = background
        self.ui_test = ui_test
        self.runtime = None
        self.pair_window = None
        self.tray = None
        self.tray_ready = False
        self.events = queue.SimpleQueue()
        self.stopping = threading.Event()
        self.service_failed = False
        self.strings = system_strings()
        self.result = 1 if ui_test else 0
        self.qr_current = None
        self.qr_image = None
        self.root.title(TITLE)
        self.root.minsize(465, 280)
        self.root.protocol("WM_DELETE_WINDOW", self._minimize)
        content = ttk.Frame(root, padding=18)
        content.pack(fill="both", expand=True)
        content.grid_columnconfigure(0, weight=1)
        content.grid_rowconfigure(5, weight=1)

        self.name = ttk.Label(content, text=TITLE, font="TkHeadingFont")
        self.name.grid(row=0, column=0, sticky="w")
        self.status = ttk.Label(content, text=self.strings["starting"])
        self.status.grid(row=1, column=0, sticky="w", pady=(6, 0))
        self.network = ttk.Label(content, wraplength=415, justify="left")
        self.network.grid(row=2, column=0, sticky="w")
        self.connect_button = ttk.Button(content, text=self.strings["connect"], command=self._open_pairing, state="disabled")
        self.connect_button.grid(row=3, column=0, sticky="w", pady=(10, 14))
        ttk.Label(content, text=self.strings["devices"], font="TkHeadingFont").grid(row=4, column=0, sticky="w")
        self.devices, devices_scroll = tree(content, ("address", "paired_at"), self.strings, 4)
        self.devices.grid(row=5, column=0, sticky="nsew", pady=(4, 0))
        devices_scroll.grid(row=5, column=1, sticky="ns", pady=(4, 0))
        self.devices.bind("<<TreeviewSelect>>", lambda *_: self._update_buttons())
        self.remove = ttk.Button(content, text=self.strings["remove"], command=self._revoke, state="disabled")
        self.remove.grid(row=6, column=0, sticky="w", pady=(6, 0))
        ttk.Separator(content).grid(row=7, column=0, columnspan=2, sticky="ew", pady=12)
        if getattr(sys, "frozen", False):
            import desktop_login

            self.login_enabled = tk.BooleanVar(root, value=False if ui_test else desktop_login.enabled())
            login = ttk.Checkbutton(content, text=self.strings["login"], variable=self.login_enabled)
            login.configure(state="disabled" if ui_test else "normal", command=None if ui_test else self._toggle_login)
            login.grid(row=8, column=0, sticky="w", pady=(0, 6))
        ttk.Label(content, text=self.strings["close_note"], wraplength=415).grid(row=9, column=0, sticky="w")
        self.stop_button = ttk.Button(content, text=self.strings["stop"], command=self._stop)
        self.stop_button.grid(row=10, column=0, sticky="w", pady=(8, 0))
        if not ui_test:
            self._create_tray()
        if background:
            self.root.after_idle(self.root.iconify)
        self.thread = threading.Thread(target=self._serve)
        self.thread.start()
        self.root.after(200, self._refresh)

    def _create_tray(self):
        try:
            import pystray

            if getattr(pystray.Icon, "HAS_DEFAULT_ACTION", True) or getattr(pystray.Icon, "HAS_MENU", True):
                icon = Image.new("RGBA", (64, 64))
                artwork = ImageDraw.Draw(icon)
                artwork.rounded_rectangle((1, 1, 62, 62), radius=13, fill="#27547d")
                for y in (17, 26, 35, 44):
                    artwork.line((16, y, 48, y), fill="white", width=4)
                self.tray = pystray.Icon(
                    "mobile-slicer-helper", icon, TITLE,
                    pystray.Menu(
                        pystray.MenuItem(self.strings["show"], lambda: self.events.put(("show", None)), default=True),
                        pystray.MenuItem(self.strings["stop"], lambda: self.events.put(("stop", None))),
                    ),
                )
                self.tray.run_detached(setup=lambda *_: self.events.put(("tray", None)))
        except Exception:
            # Tray support varies with the desktop session. The status window still works.
            self.tray = None

    def _serve(self):
        try:
            with self.start() as runtime:
                self.events.put(("ready", runtime))
                self.stopping.wait()
        except (OSError, ValueError, RuntimeError):
            self.service_failed = True
            self.events.put(("error", None))

    def _refresh(self):
        while not self.events.empty():
            event, result = self.events.get_nowait()
            if event == "ready":
                self.runtime = result
                self.name.configure(text=result.name)
                self.connect_button.configure(state="normal")
            elif event == "tray":
                if self.tray is not None:
                    try:
                        self.tray.visible = True
                        self.tray_ready = True
                        if self.background:
                            self._minimize()
                    except Exception:
                        self.tray_ready = False
            elif event == "show":
                self.root.deiconify()
                self.root.lift()
            elif event == "stop":
                self._stop()
                return
            elif event == "error":
                if not self.ui_test:
                    self.root.deiconify()
                    messagebox.showerror(TITLE, self.strings["startup_error"], parent=self.root)
                self.result = 1
                self._stop()
                return
        if self.runtime is not None:
            self._update_status()
        self.root.after(300, self._refresh)

    def _update_status(self):
        progress = self.runtime.progress()
        self.status.configure(text=self.strings["ready"] if progress is None else
                              self.strings["slicing"].format(progress=round(progress * 100)))
        discovery = self.runtime.discovery
        addresses = self._addresses()
        network = ""
        if not addresses:
            network = self.strings["offline"]
        elif discovery is not None and not discovery.advertised:
            network = self.strings["discovery"]
        self.network.configure(text=network)
        pending = self.runtime.pairings.requests()
        self.connect_button.configure(text=self.strings["requests"].format(count=len(pending)) if pending else
                                     self.strings["connect"])
        paired = self.runtime.pairings.paired()
        update_list(self.devices, {key: (item.address, datetime.fromtimestamp(item.paired_at).strftime("%x %H:%M"))
                                   for key, item in paired})
        if self.pair_window is not None:
            update_list(self.requests, {identifier: (address, code) for identifier, code, address in pending})
            self.pair_message.configure(text=self.strings["match"] if pending else self.strings["waiting"])
            self._update_qr(addresses)
        self._update_buttons()

    def _addresses(self):
        if self.ui_test:
            return UI_TEST_ADDRESSES
        discovery = self.runtime.discovery
        return () if discovery is None else discovery.addresses

    def _update_buttons(self):
        self.remove.configure(state="normal" if self.devices.selection() else "disabled")
        if self.pair_window is not None:
            state = "normal" if self.requests.selection() else "disabled"
            self.approve.configure(state=state)
            self.deny.configure(state=state)

    def _open_pairing(self):
        if self.pair_window is not None:
            self.pair_window.lift()
            return
        self.pair_window = tk.Toplevel(self.root)
        self.pair_window.title(self.strings["connect"])
        self.pair_window.transient(self.root)
        self.pair_window.protocol("WM_DELETE_WINDOW", self._close_pairing)
        content = ttk.Frame(self.pair_window, padding=18)
        content.pack(fill="both", expand=True)
        content.grid_columnconfigure(0, weight=1)
        self.pair_message = ttk.Label(content, wraplength=410)
        self.pair_message.grid(row=0, column=0, columnspan=2, sticky="w")
        self.requests, requests_scroll = tree(content, ("address", "code"), self.strings, 3)
        self.requests.grid(row=1, column=0, columnspan=2, sticky="ew", pady=(8, 4))
        requests_scroll.grid(row=1, column=2, sticky="ns", pady=(8, 4))
        self.requests.bind("<<TreeviewSelect>>", lambda *_: self._update_buttons())
        self.approve = ttk.Button(content, text=self.strings["approve"], command=lambda: self._decide(True))
        self.approve.grid(row=2, column=0, sticky="w")
        self.deny = ttk.Button(content, text=self.strings["deny"], command=lambda: self._decide(False))
        self.deny.grid(row=2, column=1, sticky="w", padx=(6, 0))
        ttk.Separator(content).grid(row=3, column=0, columnspan=2, sticky="ew", pady=12)
        self.qr_message = ttk.Label(content, wraplength=410)
        self.qr_message.grid(row=4, column=0, columnspan=2, sticky="w")
        self.address = ttk.Combobox(content, state="readonly", width=24)
        self.address.grid(row=5, column=0, columnspan=2, pady=(8, 0))
        self.address.bind("<<ComboboxSelected>>", lambda *_: self._update_qr(self._addresses()))
        self.qr = ttk.Label(content)
        self.qr.grid(row=6, column=0, columnspan=2, pady=(8, 0))
        self._update_status()

    def _close_pairing(self):
        self.pair_window.destroy()
        self.pair_window = None
        self.qr_current = None
        self.qr_image = None

    def _update_qr(self, addresses):
        if not addresses:
            self.qr_message.configure(text=self.strings["offline"])
            self.address.grid_remove()
            self.qr.grid_remove()
            return
        address = self.address.get()
        self.address.configure(values=addresses)
        if address not in addresses:
            self.address.current(0)
            address = addresses[0]
        if self.qr_current != address:
            uri = self.runtime.pairing_uri(address)
            code = qrcode.make(uri, box_size=5)
            self.qr_image = ImageTk.PhotoImage(code.get_image(), master=self.pair_window)
            self.qr.configure(image=self.qr_image)
            self.qr_current = address
        self.qr_message.configure(text=self.strings["scan"])
        if len(addresses) > 1:
            self.address.grid()
        else:
            self.address.grid_remove()
        self.qr.grid()

    def _decide(self, approve):
        selected = self.requests.selection()
        if selected:
            self.runtime.pairings.decide(selected[0], approve)
            self._update_status()

    def _revoke(self):
        selected = self.devices.selection()
        if selected:
            try:
                self.runtime.pairings.revoke(selected[0])
            except OSError:
                messagebox.showerror(TITLE, self.strings["save_error"], parent=self.root)
            self._update_status()

    def _toggle_login(self):
        import desktop_login

        try:
            desktop_login.configure(self.login_enabled.get())
        except (OSError, RuntimeError, ValueError):
            self.login_enabled.set(desktop_login.enabled())
            messagebox.showerror(TITLE, self.strings["login_error"], parent=self.root)

    def _minimize(self):
        self.background = False
        if self.pair_window is not None:
            self._close_pairing()
        if self.tray_ready:
            self.root.withdraw()
        else:
            self.root.iconify()

    def _stop(self):
        if self.stopping.is_set():
            return
        self.stopping.set()
        try:
            if self.tray is not None:
                self.tray.stop()
        finally:
            self.root.destroy()


def _exercise(window):
    if window.runtime is None:
        window.root.after(100, _exercise, window)
        return
    pairing = window.runtime.pairings
    identifier = pairing.start("127.0.0.1")
    code = pairing.requests()[0][1]
    window.connect_button.invoke()
    window.root.update_idletasks()
    if (window.pair_window is None or window.qr_image is None or window.qr_image.width() < 1
            or window.qr_current != UI_TEST_ADDRESSES[0] or window.requests.set(identifier, "code") != code):
        raise RuntimeError("The pairing window did not show the QR code and confirmation code.")
    first_image = window.qr_image
    window.address.current(1)
    window.address.event_generate("<<ComboboxSelected>>")
    if window.qr_current != UI_TEST_ADDRESSES[1] or window.qr_image is first_image:
        raise RuntimeError("The pairing QR code did not update for the selected address.")
    window.requests.selection_set(identifier)
    window._update_buttons()
    window.approve.invoke()
    token = pairing.poll(identifier)
    window._update_status()
    if token is None or not pairing.authorized(token) or len(window.devices.get_children()) != 1:
        raise RuntimeError("The connected device did not appear after approval.")
    window.devices.selection_set(window.devices.get_children()[0])
    window._update_buttons()
    window.remove.invoke()
    if pairing.authorized(token) or window.devices.get_children():
        raise RuntimeError("The connected device did not disappear after removal.")
    window.result = 0
    window.stop_button.invoke()


def show(start, background=False, *, ui_test=False):
    try:
        locale.setlocale(locale.LC_TIME, "")
    except locale.Error:
        pass
    root = tk.Tk()
    window = Window(root, start, background, ui_test=ui_test)
    if ui_test:
        def fail(_kind=None, error=None, _traceback=None):
            if window.stopping.is_set():
                return
            if sys.stderr is not None:
                timeout = "Startup timed out." if window.runtime is None else "The pairing controls timed out."
                print(f"Mobile Slicer Helper UI test failed. {error or timeout}", file=sys.stderr)
            window.result = 1
            window._stop()

        root.report_callback_exception = fail
        root.after(100, _exercise, window)
        root.after(20_000, fail)
    if sys.platform == "darwin":
        root.createcommand("::tk::mac::Quit", window._stop)
    for sig in (signal.SIGINT, signal.SIGTERM):
        signal.signal(sig, lambda *_: window.events.put(("stop", None)))
    try:
        root.mainloop()
    finally:
        window.stopping.set()
        window.thread.join()
    return 1 if ui_test and window.service_failed else window.result
