import 'dart:convert';

import 'package:flutter/services.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:kasimov_taxi/api.dart';
import 'package:kasimov_taxi/voice.dart';

void main() {
  const channel = MethodChannel('plugin.csdcorp.com/speech_to_text');
  final voice = AndroidVoice.instance;

  testWidgets(
    'T11-03 · канал Android, русский язык и восстановление после отказа',
    (t) async {
      final messenger = t.binding.defaultBinaryMessenger;
      final calls = <MethodCall>[];
      final words = <String>[];
      final results = <String?>[];
      var granted = false;
      var startAllowed = true;
      messenger.setMockMethodCallHandler(channel, (call) async {
        calls.add(call);
        return switch (call.method) {
          'initialize' => granted,
          'listen' => startAllowed,
          'locales' => <String>['en_US:English'],
          _ => true,
        };
      });

      Future<void> start() => voice.start(
        text: words.add,
        done: (Problem? error) => results.add(error?.code),
      );
      Future<void> send(String event, String value) =>
          messenger.handlePlatformMessage(
            channel.name,
            channel.codec.encodeMethodCall(MethodCall(event, value)),
            (_) {},
          );
      Future<void> speech(String text, int type) => send(
        'textRecognition',
        jsonEncode({
          'alternates': [
            {'recognizedWords': text, 'confidence': 1.0},
          ],
          'resultType': type,
        }),
      );

      await start();
      expect(results, ['microphone']);
      expect(calls.map((c) => c.method), ['initialize']);
      granted = true;
      await start();
      expect(calls.last.method, 'listen');
      expect(calls.last.arguments['localeId'], 'ru-RU');
      expect(calls.last.arguments['onDevice'], isFalse);
      await send('notifyStatus', 'listening');
      await speech('Соборная', 0);
      await speech('Соборная площадь', 2);
      await send('notifyStatus', 'done');
      expect(words, ['Соборная', 'Соборная площадь']);
      expect(results, ['microphone', null]);

      for (final (error, expected) in [
        ('error_language_not_supported', 'language'),
        ('error_language_unavailable', 'language'),
        ('error_network', 'speech_network'),
        ('error_network_timeout', 'speech_network'),
        ('error_speech_timeout', 'speech_empty'),
        ('error_no_match', 'speech_empty'),
        ('error_permission', 'microphone'),
      ]) {
        results.clear();
        await start();
        await send('notifyStatus', 'listening');
        // Android может закончить запись до отправки причины ошибки.
        await send('notifyStatus', 'notListening');
        await send('notifyStatus', 'doneNoResult');
        await send(
          'notifyError',
          jsonEncode({'errorMsg': error, 'permanent': true}),
        );
        await t.pump(const Duration(seconds: 1));
        expect(results, [expected], reason: error);
      }
      results.clear();
      await start();
      await send('notifyStatus', 'doneNoResult');
      await t.pump(const Duration(seconds: 1));
      expect(results, ['speech_empty']);

      results.clear();
      await start();
      await send('notifyStatus', 'doneNoResult');
      await voice.cancel();
      await t.pump(const Duration(seconds: 1));
      await speech('поздний текст', 2);
      expect(words.last, 'Соборная площадь');
      expect(results, isEmpty);
      startAllowed = false;
      await start();
      await t.pump(const Duration(seconds: 25));
      expect(results, ['microphone']);
      startAllowed = true;
      await start();
      await speech('музей', 2);
      expect(results, ['microphone', null]);
      expect(words.last, 'музей');
      await voice.cancel();
    },
  );
}
