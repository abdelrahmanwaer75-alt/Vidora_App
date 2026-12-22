import 'dart:async';

import 'package:flutter_riverpod/flutter_riverpod.dart';

import '../../core/storage/settings_storage.dart';

final settingsProvider =
    StateNotifierProvider<SettingsController, SettingsState>(
      (ref) => SettingsController(),
    );

class SettingsState {
  const SettingsState({this.locale = 'en', this.themeMode = 'system'});

  final String locale;
  final String themeMode;

  SettingsState copyWith({String? locale, String? themeMode}) => SettingsState(
    locale: locale ?? this.locale,
    themeMode: themeMode ?? this.themeMode,
  );
}

class SettingsController extends StateNotifier<SettingsState> {
  SettingsController({
    SettingsStorage storage = const SettingsStorage(),
    SettingsState? initial,
  }) : _storage = storage,
       super(initial ?? const SettingsState()) {
    unawaited(_restore());
  }

  static const supportedLocales = {'en', 'ar'};
  static const supportedThemeModes = {'system', 'light', 'dark'};

  final SettingsStorage _storage;

  Future<void> _restore() async {
    final stored = await _storage.read();
    final locale = supportedLocales.contains(stored.locale)
        ? stored.locale!
        : state.locale;
    final themeMode = supportedThemeModes.contains(stored.themeMode)
        ? stored.themeMode!
        : state.themeMode;
    if (locale == state.locale && themeMode == state.themeMode) return;
    state = SettingsState(locale: locale, themeMode: themeMode);
  }

  void setLocale(String value) {
    if (!supportedLocales.contains(value) || value == state.locale) return;
    state = state.copyWith(locale: value);
    unawaited(_storage.saveLocale(value));
  }

  void setTheme(String value) {
    if (!supportedThemeModes.contains(value) || value == state.themeMode) {
      return;
    }
    state = state.copyWith(themeMode: value);
    unawaited(_storage.saveThemeMode(value));
  }
}
