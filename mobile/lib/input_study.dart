import 'dart:convert';
import 'dart:io';

import 'package:uuid/uuid.dart';

import 'api.dart';
import 'input_protocol.dart';
import 'session.dart';

/// Один журнал на владельца, стенд и вид серии. Во внешний файл владелец не попадает.
class InputStudy {
  InputStudy(this.vault, int owner, this.training, this.revision)
    : key = 'v06.$owner.${training ? 'training' : 'study'}',
      steps = schedule(training);

  final Vault vault;
  final String key;
  final bool training;
  final String revision;
  final List<InputStep> steps;
  String get mode => training ? 'training' : 'study';
  late final Json _data;
  late final List<Json> rows;
  InputAttempt? current;
  bool saving = false;
  bool failed = false;
  void Function()? changed;
  Future<void> _writes = Future.value();
  Future<void> get saved => _writes;
  bool get sameRevision => _data['app_revision'] == revision;
  InputStep? get next => rows.length < steps.length ? steps[rows.length] : null;

  Future<void> load() async {
    final raw = await vault.read(key);
    final data = raw == null
        ? {
            'protocol': protocol,
            'mode': mode,
            'series_id': const Uuid().v4(),
            'app_revision': revision,
            'catalog_version': catalogVersion,
            'rows': <Json>[],
          }
        : jsonDecode(raw);
    if (data is! Json || data['mode'] != mode) {
      throw const FormatException('Чужая серия.');
    }
    _data = data;
    rows = checkedRows(data, restoring: true);
    _data['rows'] = rows;
    if (rows.isNotEmpty && rows.last['outcome'] == 'started') {
      final row = rows.last;
      row['outcome'] = 'interrupted';
      _addNote(row, 'timer_lost');
      _save();
      await saved;
    }
  }

  void prepare() {
    if (current != null || failed || saving || !sameRevision || next == null) {
      return;
    }
    current = InputAttempt._(this, next!);
    changed?.call();
  }

  void retry() {
    if (failed && !saving) _save();
  }

  // Снимок делается в момент действия. Медленная запись начала не может
  // затереть уже записанное завершение. При отказе сохраняем тот же номер.
  void _save() {
    final snapshot = jsonEncode(_data);
    saving = true;
    final write = _writes.then((_) => vault.save(key, snapshot));
    late final Future<void> done;
    done = write
        .then(
          (_) {
            failed = false;
          },
          onError: (Object error) {
            failed = true;
          },
        )
        .whenComplete(() {
          if (identical(_writes, done)) {
            saving = false;
            changed?.call();
          }
        });
    _writes = done;
    changed?.call();
  }

  Future<File> exportTo(Directory folder) async {
    if (current != null || failed || saving || rows.isEmpty) {
      throw Problem.storage;
    }
    checkedRows(_data);
    final file = File('${folder.path}/v06-$mode-${_data['series_id']}.json');
    final pending = File('${file.path}.tmp');
    await pending.writeAsString(
      '${const JsonEncoder.withIndent('  ').convert(_data)}\n',
      flush: true,
    );
    return pending.rename(file.path);
  }
}

void _addNote(Json row, String code) {
  final codes = (row['note'] as String).split(',').toSet()..remove('');
  codes.add(code);
  row['note'] = codes.join(',');
}

class InputAttempt {
  InputAttempt._(this.study, this.step);
  final InputStudy study;
  final InputStep step;
  final _watch = Stopwatch();
  bool get running => _watch.isRunning;
  int get seconds => _watch.elapsed.inSeconds;
  bool get voice => step.method == 'voice';
  bool get canType => !voice || running;
  late final Json _row;
  bool _dictated = false;
  bool _edited = false;
  bool _correction = false;
  String _previous = '';

  // Первый допустимый контакт, в том числе через экранный диктор.
  void touch(String method) {
    if (study.current != this || running || step.method != method) return;
    _watch.start();
    _row = {
      ...step.fields,
      'selected_place_id': null,
      'confirmed': false,
      'duration_ms': null,
      for (final key in corrections) key: 0,
      'outcome': 'started',
      'note': '',
    };
    study.rows.add(_row);
    study._save();
  }

  void dictate() {
    if (!voice || !running) return;
    if (_dictated) {
      _row['redictations']++;
      study._save();
    }
    _dictated = true;
    boundary();
  }

  // Завершить непрерывную правку при возврате к полю или смене действия.
  void boundary() {
    _edited = false;
    _correction = _previous.isNotEmpty;
  }

  void edit(String text, {required bool spoken}) {
    if (!running) return;
    if (spoken) {
      _previous = text;
      boundary();
      return;
    }
    if (!_edited &&
        _previous.isNotEmpty &&
        (_correction || !text.startsWith(_previous)) &&
        text != _previous) {
      _edited = true;
      _row['manual_edits']++;
      study._save();
    }
    _previous = text;
  }

  void select(String place) {
    if (!running) return;
    boundary();
    final previous = _row['selected_place_id'];
    if (previous == place) return;
    if (previous != null) _row['reselections']++;
    _row['selected_place_id'] = place;
    study._save();
  }

  void issue(String code) {
    if (!running) return;
    _addNote(_row, code);
    study._save();
  }

  void finish({bool confirmed = false, String? reason}) {
    if (study.current != this) return;
    study.current = null;
    if (!running) {
      study.changed?.call();
      return;
    }
    _watch.stop();
    _row['duration_ms'] = _watch.elapsedMilliseconds;
    _row['confirmed'] = confirmed;
    _row['outcome'] = outcome(_row);
    if (reason != null) _addNote(_row, reason);
    _previous = '';
    study._save();
  }
}
