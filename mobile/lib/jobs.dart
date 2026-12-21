import 'dart:async';

import 'package:material_ui/material_ui.dart';

import 'api.dart';
import 'rides.dart';
import 'theme.dart';
import 'trip.dart';

/// При истечении срока читаем М25. Локальный таймер не даёт прав на команду.
class _Countdown extends StatefulWidget {
  const _Countdown(this.deadline, this.refresh, this.builder);
  final Deadline deadline;
  final Future<void> Function() refresh;
  final Widget Function(int seconds) builder;
  @override
  State<_Countdown> createState() => _CountdownState();
}

class _CountdownState extends State<_Countdown> {
  Timer? timer;
  @override
  void initState() {
    super.initState();
    timer = Timer.periodic(const Duration(milliseconds: 500), (timer) {
      if (widget.deadline.expired) {
        timer.cancel();
        unawaited(widget.refresh());
      }
      setState(() {});
    });
  }

  @override
  void dispose() {
    timer?.cancel();
    super.dispose();
  }

  @override
  Widget build(BuildContext context) => widget.builder(widget.deadline.seconds);
}

class OfferCard extends StatelessWidget {
  const OfferCard(this.rides, this.offer, {super.key});
  final Rides rides;
  final Json offer;

  Future<void> _reply(String action) async {
    final id = offer['offer_id'];
    if (rides.shift?['offer']?['offer_id'] != id ||
        rides.offerEnds?.expired != false ||
        !rides.driverReady) {
      return;
    }
    await rides.driverCommand(
      '/driver/offers/$id/$action',
      orderId: offer['order_id'],
    );
  }

  @override
  Widget build(BuildContext context) {
    final id = offer['order_id'];
    final deadline = rides.offerEnds;
    if (deadline == null) return const Notice('Уточняем срок предложения');
    return _Countdown(deadline, rides.sync, (remaining) {
      final ready = remaining > 0 && rides.driverReady;
      if (remaining == 0) {
        return Notice('Срок предложения № $id истёк. Обновляем смену.');
      }
      return Panel([
        Text(
          'Предложение № $id',
          style: Theme.of(context).textTheme.titleLarge
              ?.copyWith(color: TaxiColors.amber),
        ),
        gap8,
        Notice(
          'Осталось $remaining с · подача ≈ ${minutes(offer['pickup_eta_s'])}',
          icon: Icons.timer_outlined,
        ),
        gap8,
        TripAddresses(offer),
        gap8,
        Text('${offer['price_rub']} ₽ · наличные'),
        gap12,
        FilledButton(
          onPressed: ready ? () => _reply('accept') : null,
          child: Text('Принять № $id'),
        ),
        gap8,
        OutlinedButton(
          onPressed: ready ? () => _reply('decline') : null,
          child: Text('Отказаться от № $id'),
        ),
      ]);
    });
  }
}

class JobCard extends StatelessWidget {
  const JobCard(this.rides, this.job, {super.key});
  final Rides rides;
  final Json job;

  bool get current => job['kind'] == 'current';
  bool _allowed(String command) {
    final actual = rides.shift?['current'];
    return current &&
        rides.driverReady &&
        actual != null &&
        actual['order_id'] == job['order_id'] &&
        actual['assignment_id'] == job['assignment_id'] &&
        actual['allowed_actions'].contains(command);
  }

  Future<void> _act(BuildContext context, String command) async {
    if (!_allowed(command)) return;
    final id = job['order_id'];
    final assignment = job['assignment_id'];
    final car = rides.vehicle?['plate'] ?? '№ ${job['vehicle_id']}';
    String comment = '';
    Json? body;
    if (command != 'arrive') {
      final (title, details, action) = switch (command) {
        'start' => (
          'Посадка · заказ № $id',
          'Сверьте с пассажиром адрес назначения — ${job['dropoff']['display_address']}. При другом адресе пассажир отменяет заказ до посадки и оформляет новый.',
          'Адрес верен, начать № $id',
        ),
        'complete' => (
          'Завершить заказ № $id?',
          'Подтвердите получение наличных в сумме ${job['price_rub']} ₽. После высадки следующий заказ перейдёт в подачу.',
          'Деньги получены, завершить № $id',
        ),
        'no_show' => (
          'Неявка · заказ № $id',
          'Убедитесь, что пассажир не вышел к точке подачи. При спорной позиции сообщение проверит диспетчер.',
          'Подтвердить неявку № $id',
        ),
        'breakdown' => (
          'Поломка · заказ № $id',
          'Машина $car будет отмечена неисправной. Приём остановится. По действующим заказам решение примет диспетчер.',
          'Сообщить о поломке № $id',
        ),
        _ => throw ArgumentError.value(command),
      };
      final yes = await confirm(
        context,
        title: title,
        description: details,
        action: action,
        watch: rides,
        valid: () => _allowed(command),
        dangerous: command == 'no_show' || command == 'breakdown',
        input: command == 'breakdown'
            ? TextField(
                maxLines: 3,
                decoration: const InputDecoration(
                  labelText: 'Комментарий',
                  helperText: 'Необязательно',
                ),
                onChanged: (value) => comment = value.trim(),
              )
            : null,
      );
      if (!yes || !_allowed(command)) return;
      body = switch (command) {
        'start' => {'destination_confirmed': true},
        'complete' => {'cash_received': true},
        'breakdown' => {if (comment.isNotEmpty) 'comment': comment},
        _ => null,
      };
    }
    final path = command == 'no_show' ? 'no-show' : command;
    await rides.driverCommand(
      '/driver/assignments/$assignment/$path',
      body: body,
      orderId: id,
    );
  }

  @override
  Widget build(BuildContext context) {
    final id = job['order_id'];
    final actions = job['allowed_actions'] as List;
    final question = job['dispatcher_reason'];
    final status = switch (job['status']) {
      'en_route' => 'Подача к пассажиру',
      'arrived' => 'Ожидание посадки',
      _ => statusText(job['status']),
    };
    final waiting = rides.waitingEnds;
    final style = Theme.of(context).textTheme;
    return Panel([
      Text(
        '${current ? 'Текущий' : 'Следующий'} заказ № $id',
        style: style.titleLarge?.copyWith(
          color: current ? TaxiColors.ink : TaxiColors.green,
        ),
      ),
      gap8,
      Text(status, style: style.titleMedium),
      AssignmentTimes(job),
      gap8,
      TripAddresses(job),
      gap8,
      Text('${job['price_rub']} ₽ · наличные'),
      if (question != null) ...[
        gap8,
        Notice(reasonText(question, pending: true)),
      ],
      if (!current) ...[
        gap8,
        const Notice(
          'Заказ принят. Подача начнётся после высадки.',
          color: TaxiColors.green,
          icon: Icons.check_circle_outline,
        ),
      ] else ...[
        for (final action in const {
          'arrive': 'Я прибыл',
          'start': 'Начать поездку',
          'complete': 'Завершить поездку',
        }.entries)
          if (actions.contains(action.key)) ...[
            gap12,
            FilledButton(
              onPressed: _allowed(action.key)
                  ? () => _act(context, action.key)
                  : null,
              child: Text('${action.value} № $id'),
            ),
          ],
        if (job['status'] == 'arrived' &&
            question == null &&
            waiting != null &&
            !actions.contains('no_show')) ...[
          gap8,
          _Countdown(
            waiting,
            rides.sync,
            (s) => Text(
              s > 0
                  ? 'До сообщения о неявке — $s с'
                  : 'Сверяем срок с сервером',
            ),
          ),
        ],
        if (actions.contains('no_show')) ...[
          gap12,
          OutlinedButton(
            onPressed: _allowed('no_show')
                ? () => _act(context, 'no_show')
                : null,
            child: Text('Неявка № $id'),
          ),
        ],
        if (actions.contains('breakdown')) ...[
          gap12,
          TextButton(
            style: TextButton.styleFrom(foregroundColor: TaxiColors.red),
            onPressed: _allowed('breakdown')
                ? () => _act(context, 'breakdown')
                : null,
            child: Text('Поломка · заказ № $id'),
          ),
        ],
      ],
    ]);
  }
}
