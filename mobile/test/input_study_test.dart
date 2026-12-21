import 'dart:async';
import 'dart:convert';
import 'dart:io';

import 'package:flutter_test/flutter_test.dart';
import 'package:kasimov_taxi/api.dart';
import 'package:kasimov_taxi/input_protocol.dart';
import 'package:kasimov_taxi/input_study.dart';

import '../tool/v06.dart' show summarize;
import 'support.dart';

const revision = '0123456789abcdef0123456789abcdef01234567';

class SlowVault extends MemoryVault {
  final first = Completer<void>();
  final snapshots = <String>[];

  @override
  Future<void> save(String name, String? value) async {
    snapshots.add(value!);
    if (snapshots.length == 1) await first.future;
    await super.save(name, value);
  }
}

void main() {
  late MemoryVault vault;
  late InputStudy study;
  setUp(() async {
    vault = MemoryVault();
    study = InputStudy(vault, 1, false, revision);
    await study.load();
  });

  test(
    'До касания строки нет. Серия, способ и владелец не меняются при правке',
    () async {
      study.prepare();
      study.current!.touch('keyboard');
      expect(study.current!.running, isFalse);
      study.current!.finish();
      expect(study.rows, isEmpty);
      study.prepare();
      final a = study.current!;
      a.touch('voice');
      a.dictate();
      a.edit('не сохранять', spoken: true);
      a.dictate();
      a.edit('улица', spoken: true);
      a.edit('улица 1', spoken: false);
      a.edit('улица 11', spoken: false);
      a.edit('улица 111', spoken: false);
      a.select('lenina-3a');
      a.select('lenina-3a');
      a.select('lenina-3');
      a.finish(confirmed: true);
      a.finish(reason: 'stopped');
      await study.saved;
      final row = study.rows.single;
      expect(row['initial_method'], 'voice');
      expect(row['outcome'], 'correct');
      expect(row['selected_place_id'], 'lenina-3');
      expect(row['duration_ms'], isNonNegative);
      for (final key in corrections) {
        expect(row[key], 1);
      }
      expect(vault.entries.values.single, isNot(contains('улица')));
      expect(vault.entries.values.single, isNot(contains('не сохранять')));
      for (final other in [
        InputStudy(vault, 2, false, revision),
        InputStudy(vault, 1, true, revision),
      ]) {
        await other.load();
        expect(other.rows, isEmpty);
      }
      final updated = InputStudy(vault, 1, false, 'b' * 40);
      await updated.load();
      updated.prepare();
      expect(updated.current, isNull);
      expect(updated.rows, [row]);
    },
  );

  test(
    'Потеря таймера после выбора сохраняет номер и последнее здание',
    () async {
      study.prepare();
      final a = study.current!;
      a.touch('voice');
      await study.saved;
      final first = jsonDecode(vault.entries[study.key]!)['rows'].single;
      expect(first['attempt_no'], 1);
      expect(first['outcome'], 'started');
      expect(first['duration_ms'], isNull);
      a.select('lenina-3');
      await study.saved;
      for (int i = 0; i < 2; i++) {
        study = InputStudy(vault, 1, false, revision);
        await study.load();
        final row = study.rows.single;
        expect(row['outcome'], 'interrupted');
        expect(row['note'], 'timer_lost');
        expect(row['confirmed'], false);
        expect(row['selected_place_id'], 'lenina-3');
        expect(row['duration_ms'], isNull);
        expect(study.next!.number, 2);
      }
    },
  );

  test(
    'Потерянный замер подтверждённой точки не меняет исход при перезапуске',
    () async {
      study.prepare();
      study.current!
        ..touch('voice')
        ..select('lenina-3')
        ..finish(confirmed: true);
      await study.saved;
      final stored = jsonDecode(vault.entries[study.key]!);
      stored['rows'].single
        ..['duration_ms'] = null
        ..['note'] = 'timer_lost';
      vault.entries[study.key] = jsonEncode(stored);
      study = InputStudy(vault, 1, false, revision);
      await study.load();
      expect(study.rows.single['outcome'], 'correct');
      expect(study.rows.single['duration_ms'], isNull);
    },
  );

  test(
    'Сбой записи блокирует следующую попытку. Повтор обновляет исходную строку',
    () async {
      study.prepare();
      vault.fail = true;
      study.current!
        ..touch('voice')
        ..finish(reason: 'stopped');
      await study.saved;
      expect(study.failed, isTrue);
      study.prepare();
      expect(study.current, isNull);
      vault.fail = false;
      study.retry();
      await study.saved;
      expect(study.failed, isFalse);
      expect(jsonDecode(vault.entries[study.key]!)['rows'].length, 1);
      study.prepare();
      expect(study.current!.step.number, 2);
    },
  );

  test(
    'Клавиатура. Первоначальный набор и две отдельные непрерывные правки',
    () async {
      study.prepare();
      study.current!
        ..touch('voice')
        ..finish(reason: 'stopped');
      await study.saved;
      study.prepare();
      final a = study.current!;
      a.touch('keyboard');
      for (final value in ['Л', 'Ле', 'Ленина 36', 'Ленина 3', 'Ленина 37']) {
        a.edit(value, spoken: false);
      }
      a.boundary();
      a.edit('Ленина 3', spoken: false);
      await Future<void>.delayed(const Duration(milliseconds: 25));
      a.finish(reason: 'stopped');
      await study.saved;
      expect(study.rows.last['manual_edits'], 2);
      expect(study.rows.last['duration_ms'], greaterThanOrEqualTo(20));
      expect(study.rows.last['initial_method'], 'keyboard');
    },
  );

  test('Отложенная первая запись не перекрывает завершение', () async {
    final delayed = SlowVault();
    study = InputStudy(delayed, 1, false, revision);
    await study.load();
    study.prepare();
    study.current!
      ..touch('voice')
      ..select('lenina-3a')
      ..finish(confirmed: true);
    await Future<void>.delayed(Duration.zero);
    expect(delayed.snapshots.length, 1);
    expect(study.saving, isTrue);
    delayed.first.complete();
    await study.saved;
    expect(study.saving, isFalse);
    final row = jsonDecode(delayed.entries[study.key]!)['rows'].single;
    expect(row['outcome'], 'incorrect');
    expect(row['confirmed'], true);
  });

  test('Раздельные файлы тренировки и опыта. Два экспорта и восстановление всех 24 строк', () async {
    final folder = await Directory.systemTemp.createTemp('v06-');
    addTearDown(() => folder.delete(recursive: true));
    final training = InputStudy(vault, 1, true, revision);
    await training.load();
    for (final run in [training, study]) {
      for (final step in run.steps) {
        run.prepare();
        final trial = run.current!;
        trial.touch(step.method);
        await expectLater(run.exportTo(folder), throwsA(isA<Problem>()));
        trial.select(step.task.place);
        trial.finish(confirmed: true);
        await run.saved;
      }
      run.prepare();
      expect(run.current, isNull);
      final output = await run.exportTo(folder);
      final bytes = await output.readAsBytes();
      final again = InputStudy(vault, 1, run.training, revision);
      await again.load();
      final copy = await again.exportTo(folder);
      expect(copy.path, output.path);
      expect(await copy.readAsBytes(), bytes);
      final data = jsonDecode(utf8.decode(bytes));
      expect(data['rows'].length, run.training ? 2 : 24);
      expect(
        data.keys,
        unorderedEquals([
          'mode',
          'protocol',
          'catalog_version',
          'series_id',
          'app_revision',
          'rows',
        ]),
      );
      if (run.training) {
        expect(() => summarize(data), throwsFormatException);
      } else {
        final report = summarize(data);
        expect(report['complete'], isTrue);
        expect(report['successful_pairs'], 12);
        expect(report['timed_pairs'], 12);
        expect(report['methods']['voice']['correct_fraction'], 1);
      }
    }
    expect(folder.listSync().length, 2);
  });
}
