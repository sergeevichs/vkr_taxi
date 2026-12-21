// Локальный расчёт V06. Принимает ровно один экспорт, исключает тренировку.
import 'dart:convert';
import 'dart:io';

import 'package:kasimov_taxi/api.dart' show Json;
import 'package:kasimov_taxi/input_protocol.dart';

num? _median(Iterable<int> values) {
  final sorted = values.toList()..sort();
  if (sorted.isEmpty) return null;
  final middle = sorted.length ~/ 2;
  return sorted.length.isOdd
      ? sorted[middle]
      : (sorted[middle - 1] + sorted[middle]) / 2;
}

Json summarize(Json data, {String? missingReason}) {
  final rows = checkedRows(data);
  if (data['mode'] == 'training') {
    throw const FormatException('Тренировка хранится отдельно от опыта.');
  }
  final numbers = rows.map((r) => r['attempt_no']).toSet();
  final missing = [
    for (final step in schedule(false))
      if (!numbers.contains(step.number)) step.number,
  ];
  final lost = [
    for (final r in rows)
      if (r['duration_ms'] == null) r['attempt_no'],
  ]..sort();
  final methods = <String, Json>{};
  final successful = <String, Map<String, int?>>{};
  for (final method in ['voice', 'keyboard']) {
    final subset = rows.where((r) => r['initial_method'] == method).toList();
    final times = successful[method] = {
      for (final r in subset)
        if (r['outcome'] == 'correct') r['task_id']: r['duration_ms'],
    };
    final measured = times.values.nonNulls;
    final counts = {
      for (final key in corrections)
        key: subset.fold<int>(0, (sum, r) => sum + (r[key] as int)),
    };
    methods[method] = {
      'started': subset.length,
      'correct': times.length,
      'incorrect': subset.where((r) => r['outcome'] == 'incorrect').length,
      'interrupted': subset.where((r) => r['outcome'] == 'interrupted').length,
      'correct_fraction': subset.isEmpty ? null : times.length / subset.length,
      ...counts,
      'corrections': counts.values.fold<int>(0, (a, b) => a + b),
      'timed_correct': measured.length,
      'median_ms': _median(measured),
    };
  }
  final voice = successful['voice']!;
  final keyboard = successful['keyboard']!;
  final pairs = voice.keys.toSet().intersection(keyboard.keys.toSet());
  final deltas = {
    for (final task in tasks)
      if (voice[task.id] != null && keyboard[task.id] != null)
        task.id: voice[task.id]! - keyboard[task.id]!,
  };
  final complete = missing.isEmpty && lost.isEmpty;
  return {
    for (final e in data.entries)
      if (e.key != 'rows') e.key: e.value,
    'complete': complete,
    'preliminary': !complete,
    'missing_attempt_count': missing.length,
    'missing_attempts': missing,
    if (missing.isNotEmpty) 'missing_reason': missingReason,
    'missing_time_count': lost.length,
    'missing_times': lost,
    'methods': methods,
    'successful_pairs': pairs.length,
    'timed_pairs': deltas.length,
    'voice_minus_keyboard_ms': deltas,
    'median_difference_ms': _median(deltas.values),
  };
}

void main(List<String> args) {
  if ((args.length != 3 && args.length != 4) ||
      !['control', 'study'].contains(args[0])) {
    stderr.writeln(
      'dart tool/v06.dart control|study вход.json сводка.json [причина пропусков]',
    );
    exitCode = 2;
    return;
  }
  try {
    final data = jsonDecode(File(args[1]).readAsStringSync());
    if (data is! Json || data['mode'] != args.first) {
      throw const FormatException(
        'Файл не соответствует выбранному типу серии.',
      );
    }
    final report = summarize(
      data,
      missingReason: args.length == 4 ? args.last.trim() : null,
    );
    final catalog = jsonDecode(
      File.fromUri(Platform.script.resolve('../../data/addresses.geojson'))
          .readAsStringSync(),
    );
    final places = {for (final item in catalog['features']) item['id']};
    for (final row in data['rows']) {
      final selected = row['selected_place_id'];
      if (selected != null && !places.contains(selected)) {
        throw FormatException(
          'Неизвестный адрес в попытке ${row['attempt_no']}.',
        );
      }
    }
    if (report['missing_attempt_count'] > 0 &&
        (args.length == 3 || args.last.trim().isEmpty)) {
      stderr.writeln('Укажите причину отсутствия строк в протоколе оператора.');
    }
    final output = File(args[2])..createSync(exclusive: true);
    output.writeAsStringSync(
      '${const JsonEncoder.withIndent('  ').convert(report)}\n',
    );
    stdout.writeln(
      report['complete']
          ? 'Серия полная.'
          : 'Серия неполная. Итоги предварительные.',
    );
  } on FormatException catch (error) {
    stderr.writeln('Проверьте данные V06. ${error.message}');
    exitCode = 2;
  } on FileSystemException {
    stderr.writeln(
      'Проверьте путь к исходным данным и выберите новый файл для сводки.',
    );
    exitCode = 2;
  }
}
