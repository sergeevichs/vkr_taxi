import 'dart:convert';
import 'dart:io';

import 'package:flutter_test/flutter_test.dart';
import 'package:kasimov_taxi/api.dart';
import 'package:kasimov_taxi/input_protocol.dart';

import '../tool/v06.dart' show summarize;

Json readFile(String path) =>
    jsonDecode(File('../$path').readAsStringSync()) as Json;

void main() {
  test('V06. Карточки оператора совпадают с каталогом и расписанием', () {
    final catalog = readFile('data/addresses.geojson');
    final places = (catalog['features'] as List)
        .map((row) => row['id'])
        .toSet();
    final manual = File('../data/README.md').readAsStringSync();
    expect(
      catalogVersion,
      readFile('data/routes-check.json')['catalog_version'],
    );
    expect(
      tasks.map((t) => t.id).join(' '),
      'Ц1 Л1 О1 Ц2 Л2 О2 Ц3 Л3 О3 Ц4 Л4 О4',
    );
    expect({...tasks, ...practice}.map((t) => t.place).toSet().length, 14);
    for (final task in [...tasks, ...practice]) {
      expect(places, contains(task.place));
      expect(
        manual,
        contains('| ${task.id} | ${task.prompt} | `${task.place}` |'),
      );
    }
    expect(
      [for (final step in schedule(false)) step.method].join(' '),
      'voice keyboard voice keyboard voice keyboard voice keyboard voice keyboard voice keyboard '
      'keyboard voice keyboard voice keyboard voice keyboard voice keyboard voice keyboard voice',
    );
  });

  late Json data;
  late List<Json> rows;
  setUp(() {
    data = readFile('experiments/v06/control.json');
    rows = (data['rows'] as List).cast<Json>();
  });

  test('T13-04. Три пары. Медиана разностей +1 с, разность медиан −4 с', () {
    final report = summarize(data);
    expect(report['mode'], 'control');
    expect(report['complete'], isTrue);
    final a = report['methods']['voice'];
    final b = report['methods']['keyboard'];
    for (final method in [a, b]) {
      expect(method['started'], 12);
      expect(method['correct'], 3);
      expect(method['incorrect'], 3);
      expect(method['interrupted'], 6);
      expect(method['correct_fraction'], 0.25);
    }
    expect(a['corrections'], 4);
    expect(b['corrections'], 1);
    expect(a['median_ms'], 6000);
    expect(b['median_ms'], 10000);
    expect(report['successful_pairs'], 3);
    expect(report['timed_pairs'], 3);
    expect(report['voice_minus_keyboard_ms'], {
      'Ц1': 1000,
      'Л1': -4000,
      'О1': 9000,
    });
    expect(report['median_difference_ms'], 1000);
  });

  test('Пропуски не отнимают успех, нулевое время остаётся известным', () {
    rows.removeLast();
    rows.first
      ..['duration_ms'] = null
      ..['note'] = 'timer_lost';
    rows[1]['duration_ms'] = 0;
    final report = summarize(data, missingReason: 'Проверка пропуска');
    expect(report['complete'], isFalse);
    expect(report['preliminary'], isTrue);
    expect(report['missing_attempt_count'], 1);
    expect(report['missing_time_count'], 1);
    expect(report['missing_reason'], 'Проверка пропуска');
    expect(report['missing_attempts'], [24]);
    expect(report['missing_times'], [1]);
    expect(report['methods']['voice']['started'], 11);
    expect(report['methods']['voice']['correct'], 3);
    expect(report['methods']['voice']['correct_fraction'], 3 / 11);
    expect(report['methods']['voice']['median_ms'], 13000);
    expect(report['methods']['keyboard']['median_ms'], 4000);
    expect(report['successful_pairs'], 3);
    expect(report['timed_pairs'], 2);
    expect(report['median_difference_ms'], 7500);
  });

  test('Пустые множества и непересекающиеся успехи не дают разности', () {
    rows.clear();
    var report = summarize(data);
    expect(report['missing_attempts'].length, 24);
    expect(report['methods']['keyboard']['correct_fraction'], isNull);
    expect(report['methods']['voice']['median_ms'], isNull);
    expect(report['median_difference_ms'], isNull);
    rows.addAll(
      (readFile('experiments/v06/control.json')['rows'] as List)
          .take(2)
          .cast<Json>(),
    );
    report = summarize(data);
    expect(report['successful_pairs'], 0);
    expect(report['timed_pairs'], 0);
    expect(report['median_difference_ms'], isNull);
  });
  for (final (key, value) in <(String, dynamic)>[
    ('attempt_no', 2),
    ('task_id', 'Л2'),
    ('group', 'О'),
    ('pass_no', 2),
    ('initial_method', 'keyboard'),
    ('expected_place_id', 'lenina-3a'),
    ('selected_place_id', null),
    ('confirmed', false),
    ('outcome', 'incorrect'),
    ('manual_edits', -1),
    ('duration_ms', null),
    ('duration_ms', -1),
    ('duration_ms', 1.5),
    ('transcript', 'тест'),
  ]) {
    test('Невалидная строка $key = $value отклоняется', () {
      rows.first[key] = value;
      expect(() => summarize(data), throwsFormatException);
    });
  }
  test('Нельзя заменить пропуск дублем или смешать серии', () {
    rows[1] = rows.first;
    expect(() => summarize(data), throwsFormatException);
    for (final key in ['protocol', 'mode', 'catalog_version', 'app_revision']) {
      final changed = readFile('experiments/v06/control.json')..[key] = 'other';
      expect(() => summarize(changed), throwsFormatException);
    }
  });
}
