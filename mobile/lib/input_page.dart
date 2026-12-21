import 'dart:async';

import 'package:flutter_map/flutter_map.dart' show TileProvider;
import 'package:material_ui/material_ui.dart';
import 'package:path_provider/path_provider.dart';

import 'booking.dart';
import 'input_study.dart';
import 'rides.dart';
import 'theme.dart';
import 'voice.dart';

class InputPage extends StatefulWidget {
  const InputPage(
    this.rides, {
    required this.training,
    required this.revision,
    this.voice,
    this.tiles,
    super.key,
  });
  final Rides rides;
  final bool training;
  final String revision;
  final VoiceInput? voice;
  final TileProvider Function()? tiles;

  @override
  State<InputPage> createState() => _InputPageState();
}

class _InputPageState extends State<InputPage> {
  late final AppLifecycleListener lifecycle;
  late final InputStudy study;
  Timer? ticker;
  bool loaded = false;
  bool exporting = false;
  String? message;
  String? error;

  @override
  void initState() {
    super.initState();
    final session = widget.rides.session;
    study = InputStudy(
      session.vault,
      session.userId!,
      widget.training,
      widget.revision,
    );
    lifecycle = AppLifecycleListener(
      onPause: () => study.current?.finish(reason: 'background'),
    );
    _load();
  }

  Future<void> _load() async {
    try {
      await study.load();
      if (!mounted) return;
      study.changed = _refresh;
      loaded = true;
    } catch (_) {
      error = 'Не удалось прочитать журнал. Проверьте версию и хранилище устройства. Данные не перезаписаны.';
    }
    if (mounted) setState(() {});
  }

  void _refresh() {
    if (study.failed && study.current != null) {
      study.current!.finish(reason: 'storage_error');
      return;
    }
    if (study.current?.running == true) {
      ticker ??= Timer.periodic(
        const Duration(seconds: 1),
        (_) => setState(() {}),
      );
    } else {
      ticker?.cancel();
      ticker = null;
    }
    setState(() {});
  }

  @override
  void dispose() {
    study.changed = null;
    study.current?.finish(reason: 'left');
    ticker?.cancel();
    lifecycle.dispose();
    super.dispose();
  }

  Future<void> _export() async {
    if (exporting) return;
    setState(() {
      exporting = true;
      message = error = null;
    });
    try {
      final folder = await getExternalStorageDirectory();
      if (folder == null) throw StateError('Недоступен каталог приложения.');
      if (!mounted) return;
      final file = await study.exportTo(folder);
      message = 'Файл сохранён на устройстве.\n${file.path}';
    } catch (_) {
      error = 'Не удалось сохранить файл. Проверьте свободное место и повторите экспорт.';
    } finally {
      if (mounted) setState(() => exporting = false);
    }
  }

  Widget _overview() {
    final step = study.next;
    final last = study.rows.lastOrNull;
    final missing = study.rows
        .where((row) => row['duration_ms'] == null)
        .length;
    final changedCatalog = last?['note'].contains('catalog_changed') == true;
    return TaxiList([
      Panel([
        Text(
          'Сохранено ${study.rows.length} из ${study.steps.length}',
          style: Theme.of(context).textTheme.titleMedium,
        ),
        if (last != null) ...[
          gap8,
          Text(last['confirmed'] ? 'Точка подтверждена.' : 'Попытка прервана.'),
        ],
        if (missing > 0) ...[
          gap8,
          Notice('Без замера времени — $missing. Итоги предварительные.'),
        ],
        if (!study.sameRevision) ...[
          gap8,
          const Notice(
            'Версия приложения изменилась. Выгрузите предыдущую серию.',
          ),
        ],
        if (changedCatalog) ...[
          gap8,
          const Notice('Версия справочника изменилась. Проверьте стенд.'),
        ],
        if (study.rows.isNotEmpty) ...[
          gap12,
          OutlinedButton.icon(
            onPressed: exporting ? null : _export,
            icon: const Icon(Icons.save_alt),
            label: const Text('Сохранить JSON'),
          ),
        ],
        if (message != null) ...[gap8, Text(message!)],
        if (error != null) ...[gap8, Notice(error!, color: TaxiColors.red)],
      ]),
      gap16,
      if (step != null && study.sameRevision)
        Panel([
          Text(
            'Задание ${step.number} · ${step.method == 'voice' ? 'Голос' : 'Клавиатура'}',
            style: Theme.of(context).textTheme.titleMedium,
          ),
          gap12,
          Text(step.task.prompt, style: Theme.of(context).textTheme.titleLarge),
          gap16,
          Text(
            step.method == 'voice'
                ? 'Отсчёт начнётся при нажатии на микрофон. После диктовки можно исправить текст.'
                : 'Отсчёт начнётся при нажатии на поле «Откуда». Наберите адрес мышью на экранной клавиатуре Android.',
          ),
          gap12,
          FilledButton(
            onPressed: exporting
                ? null
                : () {
                    message = error = null;
                    study.prepare();
                  },
            child: const Text('Открыть задание'),
          ),
        ])
      else if (step == null)
        const Notice(
          'Все задания пройдены. Сохраните файл для оператора.',
          color: TaxiColors.green,
        ),
    ]);
  }

  Widget _body() {
    if (!loaded) {
      if (error != null) {
        return TaxiList([Notice(error!, color: TaxiColors.red)]);
      }
      return const Center(child: CircularProgressIndicator());
    }
    final attempt = study.current;
    if (attempt != null) {
      return Booking(
        widget.rides,
        key: ObjectKey(attempt),
        attempt: attempt,
        voice: widget.voice,
        tiles: widget.tiles,
      );
    }
    if (study.saving) {
      return const Center(
        child: CircularProgressIndicator(semanticsLabel: 'Сохраняем попытку'),
      );
    }
    if (study.failed) {
      return TaxiList([
        const Notice(
          'Не удалось записать попытку. Оставьте экран открытым и повторите сохранение.',
          color: TaxiColors.red,
        ),
        gap12,
        FilledButton(
          onPressed: study.retry,
          child: const Text('Повторить сохранение'),
        ),
      ]);
    }
    return _overview();
  }

  @override
  Widget build(BuildContext context) {
    final attempt = study.current;
    final title = widget.training ? 'Тренировка' : 'Основная серия';
    final method = attempt?.voice == true ? 'Голос' : 'Клавиатура';
    return PopScope(
      canPop: attempt == null && !study.saving && !study.failed && !exporting,
      onPopInvokedWithResult: (popped, _) {
        if (!popped) attempt?.finish(reason: 'back');
      },
      child: Scaffold(
        appBar: AppBar(
          automaticallyImplyLeading: attempt == null,
          title: FittedBox(
            fit: BoxFit.scaleDown,
            child: Text(
              attempt == null
                  ? title
                  : '${widget.training ? 'Тренировка · ' : ''}$method · ${attempt.seconds} с',
            ),
          ),
          actions: [
            if (attempt != null)
              TextButton(
                onPressed: () => attempt.finish(reason: 'stopped'),
                child: Text(attempt.running ? 'Прервать' : 'Назад'),
              ),
          ],
        ),
        body: SafeArea(child: _body()),
      ),
    );
  }
}
