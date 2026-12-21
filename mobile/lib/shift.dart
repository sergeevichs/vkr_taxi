import 'package:material_ui/material_ui.dart';

import 'api.dart';
import 'jobs.dart';
import 'position.dart';
import 'rides.dart';
import 'theme.dart';
import 'taxi_map.dart';
import 'trip.dart';
import 'vehicles.dart';

const modelMovement = bool.fromEnvironment('MODEL_MOVEMENT');
const accelerated = bool.fromEnvironment('ACCELERATED');

class Shift extends StatefulWidget {
  const Shift(this.rides, this.sender, {required this.onVehicles, super.key});
  final Rides rides;
  final PositionSender sender;
  final VoidCallback onVehicles;

  @override
  State<Shift> createState() => _ShiftState();
}

class _ShiftState extends State<Shift> {
  Rides get rides => widget.rides;
  PositionSender get sender => widget.sender;
  bool checking = false;
  Problem? error;
  bool get ready => !checking && rides.driverReady;

  Future<void> _open() async {
    if (!ready || rides.vehicle == null) return;
    final id = rides.shift!['selected_vehicle_id'];
    final previous = rides.shift!['shift_no'];
    final epoch = rides.session.epoch;
    setState(() {
      checking = true;
      error = null;
    });
    try {
      await Future.wait([rides.sync(), rides.loadVehicles()]);
      bool valid() =>
          rides.session.epoch == epoch &&
          rides.driverReady &&
          !rides.onShift &&
          !rides.hasOrder &&
          rides.vehiclesError == null &&
          rides.shift?['shift_no'] == previous &&
          rides.vehicle?['vehicle_id'] == id &&
          rides.vehicle?['review_status'] == 'approved' &&
          rides.vehicle?['is_serviceable'] == true;
      if (!mounted) return;
      if (!valid()) throw Problem.changed;
      final ok = await confirm(
        context,
        title: 'Открыть смену на ${rides.vehicle!['plate']}?',
        description: 'Источник координат — это устройство. Разрешите точную геолокацию. При сворачивании приложения передача позиции и новые предложения могут прерваться.',
        action: 'Открыть смену',
        watch: rides,
        valid: valid,
      );
      if (!ok || !mounted) return;
      await sender.location.prepare(ask: true);
      if (!mounted || !valid()) return;
      await rides.driverCommand(
        '/driver/shift/open',
        body: {
          'position_source': 'device',
          'expected_shift_no': previous,
          'expected_vehicle_id': id,
        },
      );
    } on Problem catch (e) {
      if (mounted) error = e;
    } finally {
      if (mounted) {
        setState(() {
          checking = false;
        });
      }
    }
  }

  Future<void> _close(int number) async {
    if (!ready) return;
    final ok = await confirm(
      context,
      title: 'Завершить смену № $number?',
      description: 'Новых предложений не будет. Сначала нужно выполнить все принятые заказы.',
      action: 'Завершить смену',
      watch: rides,
      valid: () =>
          ready &&
          rides.shift?['shift_no'] == number &&
          rides.shift?['shift_state'] == 'open',
    );
    if (ok && mounted) {
      await rides.driverCommand(
        '/driver/shift/close',
        body: {'shift_no': number},
      );
    }
  }

  List<Widget> _position(Json state) {
    final device = state['position_source'] == 'device';
    final contact = state['has_contact'] == true;
    final usable = state['position_status'] == 'usable';
    final status = switch (state['position_status']) {
      'usable' => 'Позиция пригодна для подбора',
      'stale' => 'Координаты устарели',
      'inaccurate' =>
        'Недостаточная точность. Проверьте разрешение на точную геолокацию.',
      _ => 'Нет измерений этой смены',
    };
    return [
      gap8,
      Text(
        !device
            ? 'Источник · симулятор'
            : state['can_send_position'] == true
            ? 'Источник · это устройство'
            : 'Источник · другое устройство',
      ),
      gap8,
      Notice(
        contact ? 'Связь с источником есть' : 'Нет связи с источником',
        color: contact ? TaxiColors.green : TaxiColors.amber,
        icon: Icons.sensors,
      ),
      gap8,
      Notice(
        status,
        color: usable ? TaxiColors.green : TaxiColors.amber,
        icon: Icons.location_on_outlined,
      ),
      if (state['last_measured_at'] != null) ...[
        gap8,
        Text(
          'Измерение № ${state['last_message_no']} · ${moscowTime(state['last_measured_at'])}',
          style: Theme.of(context).textTheme.bodySmall,
        ),
      ],
      if (device && sender.error != null) ...[
        gap8,
        Notice(sender.error!.message, color: TaxiColors.red),
        if (state['can_send_position'] == true)
          TextButton(
            onPressed: ready ? sender.requestAccess : null,
            child: const Text('Проверить геолокацию'),
          ),
      ],
      if (device && state['can_claim_position'] == true) ...[
        gap8,
        OutlinedButton(
          onPressed: ready && sender.canClaim ? sender.claim : null,
          child: Text(
            sender.claiming
                ? 'Получаем точку…'
                : 'Продолжить на этом устройстве',
          ),
        ),
      ],
    ];
  }

  Widget _control(Json state) {
    final car = rides.vehicle;
    final number = state['shift_no'];
    final closing = state['shift_state'] == 'closing';
    final accepting = state['accepts_offers'] == true;
    final usable =
        car?['review_status'] == 'approved' && car?['is_serviceable'] == true;
    return Panel([
      Text(
        !rides.onShift
            ? 'Смена закрыта'
            : closing
            ? 'Завершение смены № $number'
            : 'Смена № $number',
        style: Theme.of(context).textTheme.titleLarge,
      ),
      gap12,
      if (car != null) ...[
        Text('${car['plate']} · ${carLabel(car)}'),
        if (!usable) const Notice('Проверьте допуск и исправность автомобиля.'),
      ] else if (!rides.loadingVehicles) ...[
        const Text('Выберите допущенный исправный автомобиль.'),
        gap8,
        OutlinedButton(
          onPressed: widget.onVehicles,
          child: const Text('К автомобилям'),
        ),
      ],
      if (!rides.onShift) ...[
        gap12,
        if (rides.hasOrder || rides.registering)
          const Notice('Завершите пассажирский заказ перед открытием смены.')
        else if (modelMovement)
          const Notice(
            'Смену для модельного движения открывает симулятор. После запуска обновите состояние.',
          )
        else ...[
          const Text('Источник · геолокация Android'),
          gap12,
          FilledButton(
            onPressed:
                ready &&
                    usable &&
                    !rides.loadingVehicles &&
                    rides.vehiclesError == null
                ? _open
                : null,
            child: Text(checking ? 'Проверяем смену…' : 'Открыть смену'),
          ),
        ],
        if (error != null) ...[
          gap8,
          Notice(error!.message, color: TaxiColors.red),
        ],
      ] else ...[
        ..._position(state),
        gap12,
        Text(
          accepting ? 'Приём включён' : 'Приём выключен',
          style: Theme.of(context).textTheme.titleMedium,
        ),
        if (closing) ...[
          gap12,
          const Notice(
            'Приём остановлен. Смена закроется после завершения принятых заказов.',
          ),
        ] else ...[
          gap12,
          FilledButton(
            onPressed:
                ready &&
                    (accepting ||
                        (usable &&
                            !rides.loadingVehicles &&
                            rides.vehiclesError == null))
                ? () => rides.driverCommand(
                    '/driver/shift/availability',
                    method: 'PUT',
                    body: {'shift_no': number, 'accepts_offers': !accepting},
                  )
                : null,
            child: Text(accepting ? 'Остановить приём' : 'Включить приём'),
          ),
          gap12,
          OutlinedButton(
            onPressed: ready ? () => _close(number) : null,
            child: const Text('Завершить смену'),
          ),
        ],
        gap12,
        const Text(
          'Держите приложение открытым. В фоне координаты и предложения могут не обновляться.',
        ),
      ],
    ]);
  }

  final currentCard = GlobalKey();
  final secondCard = GlobalKey();

  Widget _jump(GlobalKey card, String label, Color color) {
    return Expanded(
      child: TextButton(
        style: TextButton.styleFrom(
          foregroundColor: color,
          padding: const EdgeInsets.all(4),
        ),
        onPressed: () async {
          final target = card.currentContext;
          if (target != null) await Scrollable.ensureVisible(target);
        },
        child: FittedBox(fit: BoxFit.scaleDown, child: Text(label)),
      ),
    );
  }

  @override
  Widget build(BuildContext context) => ListenableBuilder(
    listenable: sender,
    builder: (context, _) {
      final state = rides.shift;
      final current = state?['current'] as Json?;
      final next = state?['next'] as Json?;
      final offer = state?['offer'] as Json?;
      final second = next ?? offer;
      return Column(
        children: [
          if (current != null && second != null)
            ColoredBox(
              color: Colors.white,
              child: Semantics(
                liveRegion: true,
                child: Row(
                  children: [
                    _jump(
                      currentCard,
                      'Текущий № ${current['order_id']}',
                      TaxiColors.ink,
                    ),
                    _jump(
                      secondCard,
                      '${next == null ? 'Предложение' : 'Следующий'} № ${second['order_id']}',
                      next == null ? TaxiColors.amber : TaxiColors.green,
                    ),
                  ],
                ),
              ),
            ),
          Expanded(
            child: TaxiList(
              [
                DriverNotices(rides),
                if (current != null)
                  Padding(
                    key: currentCard,
                    padding: const EdgeInsets.only(bottom: 12),
                    child: JobCard(
                      rides,
                      current,
                      key: ValueKey(current['assignment_id']),
                    ),
                  ),
                if (second != null)
                  Padding(
                    key: secondCard,
                    padding: const EdgeInsets.only(bottom: 12),
                    child: offer != null
                        ? OfferCard(
                            rides,
                            offer,
                            key: ValueKey(offer['offer_id']),
                          )
                        : JobCard(
                            rides,
                            second,
                            key: ValueKey(second['assignment_id']),
                          ),
                  ),
                if (current?['route_geometry'] != null) ...[
                  const Text('Маршрут пассажира'),
                  gap8,
                  TaxiMap(
                    pickup: current!['pickup'],
                    dropoff: current['dropoff'],
                    geometry: current['route_geometry'],
                  ),
                  gap12,
                ],
                if (state != null) _control(state),
              ],
              key: ValueKey((
                current?['assignment_id'],
                current == null ? (offer?['offer_id']) : null,
              )),
            ),
          ),
        ],
      );
    },
  );
}
