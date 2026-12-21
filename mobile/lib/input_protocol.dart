import 'api.dart' show Json;

const protocol = 'V06.1';
const catalogVersion =
    'a7950e43340753d3cfe4025b8da948b23a8b215af0c02c27cda9034e06e63be5';

class AddressTask {
  const AddressTask(this.id, this.prompt, this.place);
  final String id;
  final String prompt;
  final String place;
}

// Порядок V06. Одна карточка на оба прохода, эталон остаётся у оператора.
const tasks = [
  AddressTask('Ц1', 'улица Ленина, 3', 'lenina-3'),
  AddressTask('Л1', 'Соборная площадь, 7/8', 'sobornaya-7-8'),
  AddressTask('О1', 'Музей, Соборная площадь, 13Б', 'sobornaya-13b'),
  AddressTask('Ц2', 'Советская улица, 18', 'sovetskaya-18'),
  AddressTask('Л2', 'улица Ленина, 3А', 'lenina-3a'),
  AddressTask('О2', 'Автовокзал', 'sovetskaya-134'),
  AddressTask('Ц3', 'Московская улица, 67', 'moskovskaya-67'),
  AddressTask('Л3', 'Северная улица, 1/7', 'severnaya-1-7'),
  AddressTask('О3', 'Библиотека имени Малюгина', 'libknekhta-6'),
  AddressTask('Ц4', 'Набережная улица, 35', 'naberezhnaya-35'),
  AddressTask('Л4', 'улица Кокорева, 26А', 'kokoreva-26a'),
  AddressTask('О4', 'Больница', 'zagorodnaya-13'),
];
const practice = [
  AddressTask('Т1', 'Октябрьская улица, 8', 'oktyabrskaya-8'),
  AddressTask('Т2', 'Советская улица, 17', 'sovetskaya-17'),
];

class InputStep {
  const InputStep(this.task, this.number, this.pass, this.method);
  final AddressTask task;
  final int number;
  final int pass;
  final String method;

  Json get fields => {
    'attempt_no': number,
    'task_id': task.id,
    'group': task.id[0],
    'pass_no': pass,
    'initial_method': method,
    'expected_place_id': task.place,
  };
}

List<InputStep> schedule(bool training) {
  final cards = training ? practice : tasks;
  return [
    for (final pass in training ? [1] : [1, 2])
      for (final (index, task) in cards.indexed)
        InputStep(
          task,
          (pass - 1) * cards.length + index + 1,
          pass,
          index.isEven == pass.isOdd ? 'voice' : 'keyboard',
        ),
  ];
}

const corrections = ['redictations', 'manual_edits', 'reselections'];

String outcome(Json row) {
  if (!row['confirmed']) return 'interrupted';
  return row['selected_place_id'] == row['expected_place_id']
      ? 'correct'
      : 'incorrect';
}

bool validRevision(Object? value) =>
    value is String && RegExp(r'^[0-9a-f]{40}$').hasMatch(value);

/// Проверка до восстановления и расчёта. Пропуски допустимы только для
/// предварительной сводки. Расписание однозначно задаёт пару «задание — способ».
List<Json> checkedRows(Json data, {bool restoring = false}) {
  final mode = data['mode'];
  final training = mode == 'training';
  final control = mode == 'control';
  final id = data['series_id'];
  final revision = data['app_revision'];
  final raw = data['rows'];
  if (data.length != 6 ||
      data['protocol'] != protocol ||
      data['catalog_version'] != catalogVersion ||
      raw is! List ||
      (!control && !training && mode != 'study') ||
      (control
          ? (revision != 'control' || id != 'control')
          : (!validRevision(revision) ||
                id is! String ||
                !RegExp(r'^[0-9a-f-]{36}$').hasMatch(id)))) {
    throw const FormatException(
      'Проверьте тип серии, версию программы, протокол и справочник.',
    );
  }
  final steps = schedule(training);
  final rows = <Json>[];
  final seen = <int>{};
  for (final value in raw) {
    if (value is! Json) {
      throw const FormatException('Ожидалась строка попытки.');
    }
    final n = value['attempt_no'];
    if (n is! int ||
        n < 1 ||
        n > steps.length ||
        !seen.add(n) ||
        (restoring && n != rows.length + 1)) {
      throw const FormatException('Повтор или недопустимый номер попытки.');
    }
    final expected = steps[n - 1];
    final selected = value['selected_place_id'];
    final confirmed = value['confirmed'];
    final duration = value['duration_ms'];
    final note = value['note'];
    final active = value['outcome'] == 'started';
    if (value.length != 14 ||
        expected.fields.entries.any((e) => value[e.key] != e.value) ||
        value['pass_no'] is! int ||
        !value.containsKey('duration_ms') ||
        !value.containsKey('selected_place_id') ||
        confirmed is! bool ||
        (confirmed && selected == null) ||
        (selected != null &&
            (selected is! String || selected.trim().isEmpty)) ||
        note is! String ||
        (duration == null && note.trim().isEmpty && !active) ||
        (duration != null && (duration is! int || duration < 0)) ||
        corrections.any((key) => value[key] is! int || value[key] < 0) ||
        (expected.method == 'keyboard' && value['redictations'] != 0) ||
        (active
            ? (!restoring || n != raw.length || confirmed || duration != null)
            : value['outcome'] != outcome(value))) {
      throw FormatException('Попытка $n противоречит протоколу V06.');
    }
    rows.add(value);
  }
  return rows;
}
