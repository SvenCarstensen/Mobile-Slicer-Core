pub struct Text {
    pub starting: &'static str,
    pub ready: &'static str,
    pub slicing: &'static str,
    pub connect: &'static str,
    pub devices: &'static str,
    pub no_devices: &'static str,
    pub paired_on: &'static str,
    pub remove: &'static str,
    pub close_note: &'static str,
    pub stop: &'static str,
    pub back: &'static str,
    pub requests: &'static str,
    pub match_code: &'static str,
    pub waiting: &'static str,
    pub code: &'static str,
    pub approve: &'static str,
    pub deny: &'static str,
    pub qr_title: &'static str,
    pub scan: &'static str,
    pub address: &'static str,
    pub offline: &'static str,
    pub discovery: &'static str,
    pub unavailable: &'static str,
    pub qr_error: &'static str,
    pub startup_error: &'static str,
    pub save_error: &'static str,
    pub login: &'static str,
    pub login_error: &'static str,
    pub dismiss: &'static str,
}

impl Text {
    pub fn system() -> &'static Self {
        sys_locale::get_locales()
            .find_map(|locale| Self::for_locale(&locale))
            .unwrap_or(&EN)
    }

    pub fn for_ui_test() -> &'static Self {
        std::env::var("LANGUAGE")
            .ok()
            .and_then(|languages| languages.split(':').find_map(Self::for_locale))
            .unwrap_or_else(Self::system)
    }

    fn for_locale(locale: &str) -> Option<&'static Self> {
        let language = locale.split(['-', '_', '.', '@']).next()?;
        match language.to_ascii_lowercase().as_str() {
            "en" => Some(&EN),
            "de" => Some(&DE),
            "fr" => Some(&FR),
            "es" => Some(&ES),
            _ => None,
        }
    }
}

const EN: Text = Text {
    starting: "Starting the slicing engine…",
    ready: "Ready to connect",
    slicing: "Slicing · {progress}%",
    connect: "Connect iPad",
    devices: "Connected devices",
    no_devices: "No devices paired yet.",
    paired_on: "Paired on {date}",
    remove: "Remove device",
    close_note: "Closing this window keeps the helper running.",
    stop: "Stop helper and exit",
    back: "Back to status",
    requests: "Pairing requests",
    match_code: "Select the request with the code shown on your iPad.",
    waiting: "Open Mobile Slicer on your iPad and select this computer.",
    code: "Code",
    approve: "Confirm matching code",
    deny: "Deny request",
    qr_title: "Pairing QR code",
    scan: "If this computer is missing from the list on your iPad, scan this QR code.",
    address: "Network address",
    offline: "Join the same local network as your iPad and allow local network access if asked.",
    discovery: "Automatic discovery is unavailable. Use the QR code in Connect iPad.",
    unavailable: "Helper unavailable",
    qr_error: "The pairing QR code could not be displayed.",
    startup_error: "The helper could not start or is no longer running. If another copy is running, open its status window. Otherwise, check the installation and try again.",
    save_error: "Could not save your change. Check that the helper can write to its settings and try again.",
    login: "Start at login",
    login_error: "Could not change the startup setting. Check your system settings and try again.",
    dismiss: "Dismiss",
};

const DE: Text = Text {
    starting: "Slicer-Engine wird gestartet …",
    ready: "Bereit zum Verbinden",
    slicing: "Slicing läuft · {progress} %",
    connect: "iPad verbinden",
    devices: "Verbundene Geräte",
    no_devices: "Noch keine Geräte gekoppelt.",
    paired_on: "Gekoppelt am {date}",
    remove: "Gerät entfernen",
    close_note: "Beim Schließen dieses Fensters läuft der Helfer weiter.",
    stop: "Helfer stoppen und beenden",
    back: "Zurück zum Status",
    requests: "Kopplungsanfragen",
    match_code: "Wähle die Anfrage mit dem Code aus, der auf deinem iPad angezeigt wird.",
    waiting: "Öffne Mobile Slicer auf deinem iPad und wähle diesen Computer aus.",
    code: "Code",
    approve: "Übereinstimmenden Code bestätigen",
    deny: "Anfrage ablehnen",
    qr_title: "QR-Code zum Koppeln",
    scan: "Wenn dieser Computer auf deinem iPad fehlt, scanne diesen QR-Code.",
    address: "Netzwerkadresse",
    offline: "Verbinde beide Geräte mit demselben lokalen Netzwerk und erlaube den Netzwerkzugriff, wenn du danach gefragt wirst.",
    discovery: "Die automatische Suche ist nicht verfügbar. Verwende den QR-Code unter „iPad verbinden“.",
    unavailable: "Helfer nicht verfügbar",
    qr_error: "Der QR-Code zum Koppeln konnte nicht angezeigt werden.",
    startup_error: "Der Helfer konnte nicht starten oder wurde beendet. Wenn eine andere Instanz läuft, öffne ihr Statusfenster. Andernfalls prüfe die Installation und versuche es erneut.",
    save_error: "Die Änderung konnte nicht gespeichert werden. Prüfe, ob der Helfer seine Einstellungen speichern kann, und versuche es erneut.",
    login: "Bei der Anmeldung starten",
    login_error: "Die Starteinstellung konnte nicht geändert werden. Prüfe die Systemeinstellungen und versuche es erneut.",
    dismiss: "Schließen",
};

const FR: Text = Text {
    starting: "Démarrage du moteur de tranchage…",
    ready: "Prêt pour la connexion",
    slicing: "Tranchage · {progress} %",
    connect: "Connecter un iPad",
    devices: "Appareils connectés",
    no_devices: "Aucun appareil associé.",
    paired_on: "Associé le {date}",
    remove: "Supprimer l’appareil",
    close_note: "L’assistant continue de fonctionner après la fermeture de cette fenêtre.",
    stop: "Arrêter et quitter l’assistant",
    back: "Retour à l’état",
    requests: "Demandes d’association",
    match_code: "Sélectionnez la demande dont le code s’affiche sur votre iPad.",
    waiting: "Ouvrez Mobile Slicer sur votre iPad et sélectionnez cet ordinateur.",
    code: "Code",
    approve: "Confirmer le code correspondant",
    deny: "Refuser la demande",
    qr_title: "Code QR d’association",
    scan: "Si cet ordinateur ne figure pas sur votre iPad, scannez ce code QR.",
    address: "Adresse réseau",
    offline: "Connectez les deux appareils au même réseau local et autorisez son accès si nécessaire.",
    discovery: "La détection automatique est indisponible. Utilisez le code QR dans « Connecter un iPad ».",
    unavailable: "Assistant indisponible",
    qr_error: "Impossible d’afficher le code QR d’association.",
    startup_error: "L’assistant n’a pas pu démarrer ou ne fonctionne plus. Si une autre instance est en cours, ouvrez sa fenêtre d’état. Sinon, vérifiez l’installation et réessayez.",
    save_error: "Impossible d’enregistrer la modification. Vérifiez que l’assistant peut écrire ses réglages et réessayez.",
    login: "Lancer à l’ouverture de session",
    login_error: "Impossible de modifier le lancement automatique. Vérifiez vos réglages système et réessayez.",
    dismiss: "Fermer",
};

const ES: Text = Text {
    starting: "Iniciando el motor de laminado…",
    ready: "Listo para conectar",
    slicing: "Laminando · {progress} %",
    connect: "Conectar iPad",
    devices: "Dispositivos conectados",
    no_devices: "Aún no hay dispositivos enlazados.",
    paired_on: "Enlazado el {date}",
    remove: "Eliminar dispositivo",
    close_note: "Al cerrar esta ventana, el asistente sigue funcionando.",
    stop: "Detener y cerrar el asistente",
    back: "Volver al estado",
    requests: "Solicitudes de enlace",
    match_code: "Selecciona la solicitud con el código que aparece en tu iPad.",
    waiting: "Abre Mobile Slicer en tu iPad y selecciona este ordenador.",
    code: "Código",
    approve: "Confirmar que el código coincide",
    deny: "Rechazar solicitud",
    qr_title: "Código QR de enlace",
    scan: "Si este ordenador no aparece en tu iPad, escanea este código QR.",
    address: "Dirección de red",
    offline: "Conecta ambos dispositivos a la misma red local y permite el acceso si el sistema te lo pide.",
    discovery: "La detección automática no está disponible. Usa el código QR de «Conectar iPad».",
    unavailable: "Asistente no disponible",
    qr_error: "No se pudo mostrar el código QR de enlace.",
    startup_error: "No se pudo iniciar el asistente o ya no está en ejecución. Si hay otra instancia activa, abre su ventana de estado. Si no, comprueba la instalación e inténtalo de nuevo.",
    save_error: "No se pudo guardar el cambio. Comprueba que el asistente puede escribir su configuración e inténtalo de nuevo.",
    login: "Iniciar al comenzar sesión",
    login_error: "No se pudo cambiar el inicio automático. Comprueba los ajustes del sistema e inténtalo de nuevo.",
    dismiss: "Cerrar",
};

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn recognizes_system_locale_formats() {
        assert_eq!(Text::for_locale("de_DE.UTF-8").unwrap().connect, DE.connect);
        assert_eq!(Text::for_locale("fr-CA").unwrap().connect, FR.connect);
        assert_eq!(Text::for_locale("ES_ES").unwrap().connect, ES.connect);
        assert_eq!(Text::for_locale("en").unwrap().connect, EN.connect);
        assert!(Text::for_locale("C.UTF-8").is_none());
    }
}
