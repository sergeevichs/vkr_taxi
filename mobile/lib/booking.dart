import 'dart:async';

import 'package:flutter_map/flutter_map.dart' show TileProvider;
import 'package:material_ui/material_ui.dart';

import 'api.dart';
import 'input_protocol.dart' show catalogVersion;
import 'input_study.dart';
import 'rides.dart';
import 'taxi_map.dart';
import 'theme.dart';
import 'trip.dart';
import 'voice.dart';

class _Field {
  _Field(this.label);
  final String label;
  final controller = TextEditingController();
  final focus = FocusNode();
  int request = 0;
  Json? place;
  String? version;
  void clearSelection() {
    place = null;
    version = null;
  }

  void dispose() {
    controller.dispose();
    focus.dispose();
  }
}

class Booking extends StatefulWidget {
  const Booking(this.rides, {this.voice, this.tiles, this.attempt, super.key});
  final Rides rides;
  final VoiceInput? voice;
  final TileProvider Function()? tiles;
  final InputAttempt? attempt;

  @override
  State<Booking> createState() => _BookingState();
}

class _BookingState extends State<Booking> {
  final pickup = _Field('Откуда');
  final dropoff = _Field('Куда');
  late final VoiceInput voice = widget.voice ?? AndroidVoice.instance;
  late final AppLifecycleListener lifecycle;
  _Field? active;
  _Field? listening;
  int speechRun = 0;
  int calculation = 0;
  Timer? debounce;
  Timer? ticker;
  Json? quote;
  Deadline? deadline;
  bool calculating = false;
  bool searching = false;
  Problem? searchError;
  Problem? quoteError;
  String? note;
  String? speechError;
  Json? choice;
  List<Json> items = [];
  String? version;
  Rides get rides => widget.rides;
  InputAttempt? get attempt => widget.attempt;
  bool get complete => pickup.place != null && dropoff.place != null;

  @override
  void initState() {
    super.initState();
    for (final field in [pickup, dropoff]) {
      field.focus.addListener(() {
        if (field.focus.hasFocus && active != field) {
          _edit(field, field.controller.text, changed: false);
        }
      });
    }
    lifecycle = AppLifecycleListener(
      onPause: () {
        setState(_silence);
      },
    );
  }

  @override
  void dispose() {
    debounce?.cancel();
    ticker?.cancel();
    _silence();
    lifecycle.dispose();
    pickup.dispose();
    dropoff.dispose();
    super.dispose();
  }

  void _invalidate() {
    ++calculation;
    calculating = false;
    ticker?.cancel();
    quote = null;
    deadline = null;
    quoteError = null;
    rides.bookingError = null;
    note = null;
  }

  void _silence() {
    ++speechRun;
    if (listening != null) unawaited(voice.cancel());
    listening = null;
    speechError = null;
  }

  void _endSearch() {
    _silence();
    if (active != null) active!.request++;
    debounce?.cancel();
    active = null;
    choice = null;
    items = [];
    searching = false;
    searchError = null;
    FocusManager.instance.primaryFocus?.unfocus();
  }

  void _edit(
    _Field field,
    String text, {
    bool spoken = false,
    bool changed = true,
  }) {
    if (!spoken) attempt?.touch('keyboard');
    if (attempt != null && !attempt!.running) return;
    if (changed) attempt?.edit(text, spoken: spoken);
    if (!spoken) _silence();
    if (active != null && active != field) active!.request++;
    debounce?.cancel();
    final request = ++field.request;
    final query = text.trim();
    setState(() {
      active = field;
      if (changed) {
        field.clearSelection();
        _invalidate();
      }
      searchError = null;
      items = [];
      choice = null;
      searching = query.isNotEmpty;
      if (searching) {
        debounce = Timer(
          const Duration(milliseconds: 280),
          () => _search(field, query, request),
        );
      }
    });
  }

  Future<void> _search(_Field field, String query, int request) async {
    bool valid() => mounted && active == field && field.request == request;
    if (!valid()) return;
    try {
      final data = await rides.session.request(
        'GET',
        '/places',
        query: {'q': query},
      );
      if (!valid()) return;
      if (attempt != null && data['catalog_version'] != catalogVersion) {
        attempt!.finish(reason: 'catalog_changed');
        return;
      }
      items = (data['items'] as List).cast<Json>();
      version = data['catalog_version'];
    } on Problem catch (e) {
      if (valid()) {
        searchError = e;
        attempt?.issue('search_error');
      }
    } finally {
      if (valid()) {
        setState(() {
          searching = false;
        });
      }
    }
  }

  Future<void> _dictate(_Field field) async {
    attempt?.touch('voice');
    if (attempt != null && (!attempt!.voice || !attempt!.running)) return;
    final shouldStop = listening == field;
    FocusManager.instance.primaryFocus?.unfocus();
    _silence();
    if (shouldStop) {
      setState(() {});
      return;
    }
    attempt?.dictate();
    _edit(field, field.controller.text, spoken: true, changed: false);
    final run = ++speechRun;
    setState(() {
      listening = field;
    });
    bool valid() =>
        mounted && run == speechRun && listening == field && active == field;
    await voice.start(
      text: (value) {
        if (!valid() || value.isEmpty) return;
        field.controller.value = TextEditingValue(
          text: value,
          selection: TextSelection.collapsed(offset: value.length),
        );
        _edit(field, value, spoken: true);
      },
      done: (problem) {
        if (!valid()) return;
        if (problem != null) attempt?.issue('speech_error');
        setState(() {
          listening = null;
          speechError = problem?.message;
        });
      },
    );
  }

  void _preview(Json item) {
    attempt?.select(item['id']);
    FocusManager.instance.primaryFocus?.unfocus();
    setState(() {
      _silence();
      ++active!.request;
      choice = item;
    });
  }

  void _confirm() {
    if (attempt != null) {
      attempt!.finish(confirmed: true);
      return;
    }
    final field = active!;
    final other = field == pickup ? dropoff : pickup;
    final place = choice!;
    setState(() {
      _invalidate();
      if (other.place != null && other.version != version) {
        other.clearSelection();
        note = 'Справочник изменился. Выберите «${other.label}» повторно.';
      }
      if (other.place?['id'] == place['id']) {
        field.clearSelection();
        note = 'Выберите разные точки отправления и назначения.';
      } else {
        field.place = place;
        field.version = version;
        field.controller.text = place['display_address'];
      }
      _endSearch();
    });
  }

  Future<void> _calculate() async {
    if (!complete || calculating || rides.registering) return;
    _endSearch();
    _invalidate();
    setState(() {
      calculating = true;
    });
    final request = calculation;
    final a = pickup.place!['id'];
    final b = dropoff.place!['id'];
    bool valid() =>
        mounted &&
        request == calculation &&
        pickup.place?['id'] == a &&
        dropoff.place?['id'] == b;
    try {
      final data = await rides.session.request(
        'POST',
        '/quotes',
        body: {
          'pickup_id': a,
          'dropoff_id': b,
          'catalog_version': pickup.version,
        },
      );
      if (!valid()) return;
      quote = data;
      deadline = Deadline(data['expires_at'], data['server_time']);
      ticker = Timer.periodic(const Duration(seconds: 1), (timer) {
        if (deadline!.expired) timer.cancel();
        setState(() {});
      });
    } on Problem catch (e) {
      if (!valid()) return;
      if (e.code == 'catalog_changed') {
        pickup.clearSelection();
        dropoff.clearSelection();
      }
      quoteError = e;
    } finally {
      if (mounted && request == calculation) {
        setState(() {
          calculating = false;
        });
      }
    }
  }

  Widget _address(_Field field) {
    final label = field.label;
    final hasText = field.controller.text.isNotEmpty;
    final mic = listening == field;
    return Column(
      crossAxisAlignment: CrossAxisAlignment.stretch,
      children: [
        Row(
          children: [
            Expanded(
              child: Text(
                label,
                style: Theme.of(context).textTheme.titleMedium,
              ),
            ),
            if (hasText)
              IconButton(
                tooltip: 'Очистить «$label»',
                icon: const Icon(Icons.clear),
                onPressed: () {
                  field.controller.clear();
                  _edit(field, '');
                  field.focus.requestFocus();
                },
              ),
            Listener(
              onPointerDown: (_) => attempt?.touch('voice'),
              child: IconButton.filledTonal(
                tooltip: mic
                    ? 'Остановить диктовку «$label»'
                    : 'Продиктовать «$label»',
                icon: Icon(mic ? Icons.stop_rounded : Icons.mic_none),
                onPressed: attempt?.voice == false
                    ? null
                    : () => _dictate(field),
              ),
            ),
          ],
        ),
        gap8,
        Listener(
          onPointerDown: (_) => attempt?.touch('keyboard'),
          child: Semantics(
            label: label,
            child: TextField(
              key: ValueKey(label),
              enabled: attempt?.canType ?? true,
              controller: field.controller,
              focusNode: field.focus,
              minLines: 1,
              maxLines: null,
              keyboardType: TextInputType.streetAddress,
              textInputAction: TextInputAction.search,
              decoration: InputDecoration(
                hintText: field == pickup ? 'Адрес подачи' : 'Место назначения',
                hintMaxLines: 2,
                suffixIcon: field.place != null
                    ? const Icon(
                        Icons.check_circle_outline,
                        color: TaxiColors.green,
                        semanticLabel: 'Подтверждено',
                      )
                    : null,
              ),
              onTap: () {
                attempt?.touch('keyboard');
                attempt?.boundary();
                if (active != field || listening != null) {
                  _edit(field, field.controller.text, changed: false);
                }
              },
              onChanged: (value) => _edit(field, value),
              onSubmitted: (value) {
                attempt?.boundary();
                _edit(field, value, changed: false);
              },
            ),
          ),
        ),
        if (active == field) ...[
          if (mic) ...[
            gap8,
            Notice(
              'Слушаю · $label',
              color: TaxiColors.blue,
              icon: Icons.mic_none,
            ),
          ],
          if (speechError != null) ...[gap8, Notice(speechError!)],
          if (searching) ...[
            gap12,
            const LinearProgressIndicator(semanticsLabel: 'Поиск адресов'),
          ] else if (searchError != null) ...[
            gap12,
            Failure(
              searchError!,
              () => _edit(field, field.controller.text, changed: false),
            ),
          ] else if (items.isEmpty &&
              field.controller.text.trim().isNotEmpty) ...[
            gap12,
            const Text('Ничего не найдено. Уточните адрес в Касимове.'),
          ] else
            for (final item in items) ...[
              gap8,
              OutlinedButton(
                style: OutlinedButton.styleFrom(
                  alignment: Alignment.centerLeft,
                  padding: const EdgeInsets.all(12),
                ),
                onPressed: () => _preview(item),
                child: Text(item['display_address']),
              ),
            ],
          if (attempt == null)
            Align(
              alignment: Alignment.centerLeft,
              child: TextButton(
                onPressed: () => setState(_endSearch),
                child: const Text('Закрыть поиск'),
              ),
            ),
        ],
      ],
    );
  }

  Widget _previewPoint() {
    final first = active == pickup;
    return TaxiList(key: const ValueKey('preview'), [
      TaxiMap(
        pickup: first ? choice : null,
        dropoff: first ? null : choice,
        tiles: widget.tiles,
        onLoadError: () => attempt?.issue('map_error'),
        confirmation: (ready) => Column(
          crossAxisAlignment: CrossAxisAlignment.stretch,
          children: [
            gap12,
            Panel([
              Text(
                first ? 'Точка подачи' : 'Точка назначения',
                style: Theme.of(context).textTheme.titleMedium,
              ),
              gap8,
              Text(choice!['display_address']),
              gap16,
              FilledButton(
                onPressed: ready ? _confirm : null,
                child: Text(
                  first ? 'Подтвердить подачу' : 'Подтвердить назначение',
                ),
              ),
              gap8,
              TextButton(
                onPressed: () => setState(() {
                  choice = null;
                }),
                child: const Text('К списку адресов'),
              ),
            ]),
          ],
        ),
      ),
    ]);
  }

  Widget _fare(Json data) {
    final expired = deadline!.expired;
    final eta = data['pickup_eta_s'];
    final canOrder =
        !expired &&
        rides.bookingError == null &&
        data['availability'] == 'available' &&
        eta != null;
    return Panel([
      TravelStats(data),
      gap12,
      if (data['availability'] == 'no_driver')
        const Notice('Сейчас нет подходящей машины.')
      else if (eta == null)
        const Notice('Время подачи пока недоступно')
      else
        Notice(
          'Подача ≈ ${minutes(eta)} · расчёт в ${moscowTime(data['server_time'])}',
          color: TaxiColors.green,
          icon: Icons.local_taxi_outlined,
        ),
      gap16,
      Text(
        '${data['price_rub']} ₽ · наличные',
        style: Theme.of(context).textTheme.titleLarge,
      ),
      gap8,
      Text(
        expired
            ? 'Срок расчёта истёк'
            : 'Расчёт действует ещё ${deadline!.seconds} с',
      ),
      gap16,
      if (canOrder)
        FilledButton(
          onPressed: rides.available && rides.passengerError == null
              ? () {
                  if (deadline?.expired == false) {
                    rides.placeOrder(data['quote_id']);
                  }
                }
              : null,
          child: Text('Заказать за ${data['price_rub']} ₽'),
        )
      else
        FilledButton(
          onPressed: _calculate,
          child: Text(
            expired || rides.bookingError != null
                ? 'Обновить расчёт'
                : 'Проверить ещё раз',
          ),
        ),
    ]);
  }

  @override
  Widget build(BuildContext context) {
    if (attempt == null && rides.registering) {
      return TaxiList([
        const Notice('Проверяем, создан ли заказ', icon: Icons.sync),
        gap12,
        if (rides.passengerError != null)
          Failure(rides.passengerError!, rides.sync)
        else
          const LinearProgressIndicator(),
      ]);
    }
    if (choice != null) return _previewPoint();
    final editing = active != null;
    return TaxiList([
      if (attempt == null && rides.passengerError != null) ...[
        Failure(rides.passengerError!, rides.sync),
        gap12,
      ],
      if (!editing && (pickup.place != null || dropoff.place != null)) ...[
        TaxiMap(
          pickup: pickup.place,
          dropoff: dropoff.place,
          geometry: quote?['route_geometry'],
          tiles: widget.tiles,
        ),
        gap12,
      ],
      Panel([
        _address(pickup),
        if (attempt == null) ...[gap12, _address(dropoff)],
      ], key: const ValueKey('addresses')),
      if (note != null) ...[gap12, Notice(note!)],
      if (!editing && attempt == null) ...[
        if (quoteError != null) ...[
          gap12,
          Notice(quoteError!.message, color: TaxiColors.red),
        ],
        if (rides.bookingError != null) ...[
          gap12,
          Notice(rides.bookingError!.message, color: TaxiColors.red),
        ],
        gap16,
        if (rides.onShift)
          const Notice('Завершите смену водителя перед заказом.')
        else if (quote != null)
          _fare(quote!)
        else
          FilledButton(
            onPressed: complete && !calculating && rides.available
                ? _calculate
                : null,
            child: Text(
              calculating
                  ? 'Считаем маршрут…'
                  : quoteError == null
                  ? 'Рассчитать поездку'
                  : 'Повторить расчёт',
            ),
          ),
      ],
    ]);
  }
}
