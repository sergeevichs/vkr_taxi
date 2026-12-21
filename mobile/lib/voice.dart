import 'dart:async';

import 'package:speech_to_text/speech_to_text.dart';

import 'api.dart';

abstract interface class VoiceInput {
  Future<void> start({
    required void Function(String) text,
    required void Function(Problem?) done,
  });
  Future<void> cancel();
}

/// У платформы один распознаватель и один набор обработчиков на процесс.
class AndroidVoice implements VoiceInput {
  AndroidVoice._();
  static final instance = AndroidVoice._();
  final SpeechToText _speech = SpeechToText();
  int _run = 0;
  void Function(Problem?)? _done;
  Timer? _deadline;
  Future<bool>? _initializing;
  Future<void>? _closing;
  static const _listenFor = Duration(seconds: 20);
  static const _unavailable = Problem(
    'microphone',
    'Проверьте доступ к микрофону и службу распознавания. Можно ввести адрес с клавиатуры.',
  );
  static const _missing = Problem(
    'language',
    'Русская речь недоступна. Введите адрес с клавиатуры.',
  );

  static const _silent = Problem(
    'speech_empty',
    'Речь не распознана. Повторите адрес или введите его с клавиатуры.',
  );

  void _finish(Problem? problem) {
    _deadline?.cancel();
    final callback = _done;
    _done = null;
    callback?.call(problem);
  }

  Future<bool> _init() async {
    try {
      return await _speech.initialize(
        options: [SpeechToText.androidNoBluetooth],
        onStatus: (status) {
          if (status == SpeechToText.doneStatus && _done != null) {
            // Android может прислать причину отказа сразу после конца записи.
            _deadline?.cancel();
            _deadline = Timer(
              const Duration(milliseconds: 250),
              () => _finish(_silent),
            );
          }
        },
        onError: (error) => _finish(switch (error.errorMsg) {
          'error_language_not_supported' ||
          'error_language_unavailable' => _missing,
          'error_no_match' || 'error_speech_timeout' => _silent,
          'error_network' ||
          'error_network_timeout' ||
          'error_server_disconnected' => const Problem(
            'speech_network',
            'Служба распознавания недоступна. Проверьте сеть или введите адрес с клавиатуры.',
          ),
          _ => _unavailable,
        }),
      );
    } finally {
      _initializing = null;
    }
  }

  @override
  Future<void> start({
    required void Function(String) text,
    required void Function(Problem?) done,
  }) async {
    final run = ++_run;
    await _closing;
    if (run != _run) return;
    _done = done;
    bool valid() => _run == run && _done != null;
    try {
      final ok = await (_initializing ??= _init());
      if (!valid()) return;
      if (!ok) {
        _finish(_unavailable);
        return;
      }
      // На Android 13+ список локальных языков не отражает сетевую
      // диктовку. Запрашиваем русский непосредственно у распознавателя.
      _deadline = Timer(_listenFor + const Duration(seconds: 2), () {
        if (!valid()) return;
        _finish(_unavailable);
        if (run == _run) unawaited(cancel());
      });
      await _speech.listen(
        listenOptions: SpeechListenOptions(
          localeId: 'ru-RU',
          listenMode: ListenMode.dictation,
          cancelOnError: true,
          listenFor: _listenFor,
        ),
        onResult: (result) {
          if (!valid()) return;
          final words = result.recognizedWords;
          if (words.isNotEmpty) text(words);
          if (result.finalResult && valid()) {
            _finish(words.isEmpty ? _silent : null);
          }
        },
      );
    } catch (_) {
      if (valid()) _finish(_unavailable);
    }
  }

  @override
  Future<void> cancel() {
    ++_run;
    _deadline?.cancel();
    _done = null;
    return _closing = _cancel();
  }

  Future<void> _cancel() async {
    try {
      await _speech.cancel();
    } catch (_) {
      // Разрешение могло быть отозвано. Сеанс уже закрыт локально.
    }
  }
}
