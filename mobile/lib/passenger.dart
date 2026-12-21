import 'package:material_ui/material_ui.dart';

import 'api.dart';
import 'booking.dart';
import 'rides.dart';
import 'taxi_map.dart';
import 'theme.dart';
import 'trip.dart';

class PassengerPage extends StatelessWidget {
  const PassengerPage(this.rides, {required this.onHistory, super.key});
  final Rides rides;
  final VoidCallback onHistory;

  @override
  Widget build(BuildContext context) {
    final order = rides.order;
    if (order == null || rides.registering) return Booking(rides);
    return OrderCard(
      order,
      rides: rides,
      onHistory: onHistory,
      key: ValueKey(order['order_id']),
    );
  }
}

class OrderCard extends StatefulWidget {
  const OrderCard(this.order, {this.rides, this.onHistory, super.key});
  final Json order;
  final Rides? rides;
  final VoidCallback? onHistory;

  @override
  State<OrderCard> createState() => _OrderCardState();
}

class _OrderCardState extends State<OrderCard> {
  bool busy = false;
  Problem? error;

  Future<void> _cancel() async {
    if (busy) return;
    final rides = widget.rides!;
    final id = widget.order['order_id'];
    bool valid() =>
        rides.available &&
        rides.passengerError == null &&
        rides.order?['order_id'] == id &&
        rides.order!['allowed_actions'].contains('cancel');
    if (!valid()) return;
    final ok = await confirm(
      context,
      title: 'Отменить заказ № $id?',
      description:
          '${widget.order['pickup']['display_address']} → ${widget.order['dropoff']['display_address']}. Восстановить отменённый заказ нельзя.',
      action: 'Да, отменить № $id',
      dangerous: true,
      watch: rides,
      valid: valid,
    );
    if (!ok || !mounted || busy) return;
    setState(() {
      busy = true;
      error = null;
    });
    try {
      await rides.session.command('/orders/$id/cancel');
    } on Problem catch (e) {
      if (mounted) error = e;
    } finally {
      if (mounted) await rides.sync();
      if (mounted) {
        setState(() {
          busy = false;
        });
      }
    }
  }

  @override
  Widget build(BuildContext context) {
    final value = widget.order;
    final rides = widget.rides;
    final id = value['order_id'];
    final status = value['status'];
    final car = value['assignment'] as Json?;
    final isFinal = finished(value);
    final showEta = status == 'waiting' || status == 'en_route';
    final canCancel =
        rides != null && value['allowed_actions'].contains('cancel');
    final reason = value['finish_reason'];
    final question = value['dispatcher_reason'];
    final stale =
        rides != null && (!rides.available || rides.passengerError != null);
    final style = Theme.of(context).textTheme;
    return TaxiList([
      if (rides?.passengerError != null) ...[
        const Notice('Нет свежих данных. Показан последний ответ сервера.'),
        gap8,
        Failure(rides!.passengerError!, rides.sync),
        gap12,
      ],
      Panel([
        Text('Заказ № $id', style: style.titleMedium),
        gap8,
        Text(
          statusText(status),
          style: style.headlineSmall?.copyWith(
            color: isFinal && status != 'completed'
                ? TaxiColors.red
                : status == 'searching' || status == 'waiting'
                ? TaxiColors.amber
                : TaxiColors.green,
          ),
        ),
        gap8,
        if (status == 'searching')
          const Text('Подбираем водителя. Номер и цена сохраняются.'),
        if (status == 'waiting')
          const Text('Водитель принял заказ и завершает предыдущую поездку.'),
        if (question != null) ...[
          gap8,
          Notice(reasonText(question, pending: true)),
        ],
        if (reason != null) Text(reasonText(reason)),
        if (car != null && status != 'searching') ...[
          if (showEta) ...[
            gap12,
            Notice(
              car['pickup_eta_s'] == null || car['eta_updated_at'] == null
                  ? 'Уточняем время подачи'
                  : 'Подача ≈ ${minutes(car['pickup_eta_s'])} · расчёт в ${moscowTime(car['eta_updated_at'])}',
              color: TaxiColors.blue,
              icon: Icons.schedule,
            ),
          ],
          if (status == 'arrived')
            Text('Прибытие в ${moscowTime(car['arrived_at'])}'),
          gap12,
          Text(car['plate'], style: style.titleLarge),
          Text(carLabel(car)),
          Text('Водитель · ${car['driver_name']}'),
          AssignmentTimes(car),
        ],
        gap12,
        TripAddresses(value),
        gap12,
        TravelStats(value),
        gap12,
        Text('Согласовано · ${value['price_rub']} ₽', style: style.titleMedium),
        if (!isFinal) const Text('Оплата наличными'),
        if (isFinal && status != 'completed')
          const Text('Факт оплаты не подтверждён'),
        gap8,
        Text(
          'Создан ${moscowTime(value['created_at'], withDate: true)}',
          style: style.bodySmall,
        ),
        if (value['finished_at'] != null)
          Text(
            'Закрыт ${moscowTime(value['finished_at'], withDate: true)}',
            style: style.bodySmall,
          ),
      ]),
      if (widget.order['route_geometry'] != null) ...[
        gap12,
        TaxiMap(
          pickup: value['pickup'],
          dropoff: value['dropoff'],
          geometry: value['route_geometry'],
        ),
      ],
      if (error != null && !isFinal) ...[
        gap12,
        Notice(error!.message, color: TaxiColors.red),
      ],
      if (canCancel) ...[
        gap16,
        if (rides.session.pending('/orders/$id/cancel') != null && !busy)
          const Notice(
            'Ответ об отмене не получен. Проверьте состояние или повторите отмену.',
          ),
        OutlinedButton(
          style: OutlinedButton.styleFrom(foregroundColor: TaxiColors.red),
          onPressed: busy || stale ? null : _cancel,
          child: Text('Отменить заказ № $id'),
        ),
      ],
      if (isFinal && rides != null) ...[
        gap16,
        FilledButton(
          onPressed: stale ? null : rides.dismiss,
          child: const Text('Новая поездка'),
        ),
        gap8,
        OutlinedButton(
          onPressed: widget.onHistory,
          child: const Text('Открыть историю'),
        ),
      ],
    ]);
  }
}

class History extends StatefulWidget {
  const History(this.rides, {super.key});
  final Rides rides;
  @override
  State<History> createState() => _HistoryState();
}

class _HistoryState extends State<History> {
  final items = <Json>[];
  String? cursor;
  Problem? error;
  bool busy = false;
  @override
  void initState() {
    super.initState();
    _load();
  }

  Future<void> _load({bool reset = false}) async {
    if (busy) return;
    setState(() {
      if (reset) {
        items.clear();
        cursor = null;
      }
      busy = true;
      error = null;
    });
    try {
      final data = await widget.rides.session.request(
        'GET',
        '/orders',
        query: {'cursor': ?cursor},
      );
      if (!mounted) return;
      items.addAll((data['items'] as List).cast<Json>());
      cursor = data['next_cursor'];
    } on Problem catch (e) {
      if (mounted) error = e;
    } finally {
      if (mounted) {
        setState(() {
          busy = false;
        });
      }
    }
  }

  Future<void> _open(int id) async {
    if (busy) return;
    setState(() {
      busy = true;
      error = null;
    });
    try {
      final data = await widget.rides.session.request('GET', '/orders/$id');
      if (!mounted) return;
      await Navigator.of(context).push(
        MaterialPageRoute<void>(
          builder: (_) => Scaffold(
            appBar: AppBar(title: const Text('История')),
            body: SafeArea(child: OrderCard(data)),
          ),
        ),
      );
    } on Problem catch (e) {
      if (mounted) error = e;
    } finally {
      if (mounted) {
        setState(() {
          busy = false;
        });
      }
    }
  }

  @override
  Widget build(BuildContext context) => RefreshIndicator(
    onRefresh: () => _load(reset: true),
    child: ListView.builder(
      padding: const EdgeInsets.all(16),
      physics: const AlwaysScrollableScrollPhysics(),
      itemCount: items.length + 1,
      itemBuilder: (context, index) {
        if (index == items.length) {
          if (busy) return const LinearProgressIndicator();
          if (error != null) return Failure(error!, () => _load(reset: true));
          if (items.isEmpty) return const Text('Вы ещё не заказывали поездок.');
          if (cursor != null) {
            return OutlinedButton(
              onPressed: _load,
              child: const Text('Показать ещё'),
            );
          }
          return const SizedBox.shrink();
        }
        final trip = items[index];
        return Padding(
          padding: const EdgeInsets.only(bottom: 12),
          child: Panel([
            Text(
              '№ ${trip['order_id']} · ${moscowTime(trip['created_at'], withDate: true)}',
              style: Theme.of(context).textTheme.bodySmall,
            ),
            gap8,
            Text(
              statusText(trip['status']),
              style: Theme.of(context).textTheme.titleMedium,
            ),
            gap8,
            TripAddresses(trip),
            gap8,
            Text('Согласовано · ${trip['price_rub']} ₽'),
            gap8,
            OutlinedButton(
              onPressed: busy ? null : () => _open(trip['order_id']),
              child: Text('Заказ № ${trip['order_id']}'),
            ),
          ]),
        );
      },
    ),
  );
}
