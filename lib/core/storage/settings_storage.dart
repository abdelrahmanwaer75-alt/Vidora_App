import 'package:flutter_secure_storage/flutter_secure_storage.dart';

/// Preferences read back from device storage on startup.
class StoredSettings {
  const StoredSettings({this.locale, this.themeMode});

  final String? locale;
  final String? themeMode;
}

/// Persists the language and theme choices across restarts.
///
/// The values are not secrets, but the app already depends on
/// [FlutterSecureStorage] for the session, so preferences reuse it instead of
/// pulling in a second key-value plugin.
class SettingsStorage {
  const SettingsStorage({
    FlutterSecureStorage storage = const FlutterSecureStorage(),
  }) : _storage = storage;

  static const localeKey = 'vidora_locale';
  static const themeModeKey = 'vidora_theme_mode';

  final FlutterSecureStorage _storage;

  Future<StoredSettings> read() async {
    try {
      return StoredSettings(
        locale: await _storage.read(key: localeKey),
        themeMode: await _storage.read(key: themeModeKey),
      );
    } catch (_) {
      // Storage can be unavailable (for example on desktop test hosts); the
      // app then keeps its defaults instead of failing to start.
      return const StoredSettings();
    }
  }

  Future<void> saveLocale(String locale) => _write(localeKey, locale);

  Future<void> saveThemeMode(String themeMode) =>
      _write(themeModeKey, themeMode);

  Future<void> _write(String key, String value) async {
    try {
      await _storage.write(key: key, value: value);
    } catch (_) {
      // A preference that cannot be saved must never break the UI.
    }
  }
}
