import 'package:material_ui/material_ui.dart';

import 'api.dart';
import 'theme.dart';

String minutes(num seconds) =>
    seconds == 0 ? '0 мин' : '${(seconds / 60).ceil()} мин';
String distance(num meters) => meters < 1000
    ? '${meters.round()} м'
    : '${(meters / 1000).toStringAsFixed(1).replaceFirst('.', ',')} км';
String carLabel(Json car) => "${car['color']} · ${car['make']} ${car['model']}";

String statusText(String status) => switch (status) {
  'searching' => 'Ищем машину',
  'waiting' => 'Ожидает освобождения',
  'en_route' => 'Машина едет к вам',
  'arrived' => 'Машина прибыла',
  'in_trip' => 'В поездке',
  'completed' => 'Поездка завершена',
  'cancelled' => 'Заказ отменён',
  'unfulfilled' => 'Машину найти не удалось',
  'interrupted' => 'Поездка прервана',
  _ => 'Уточняем статус',
};

String reasonText(String code, {bool pending = false}) => switch (code) {
  'passenger_cancelled' => 'Отмена пассажиром',
  'no_show' => 'Пассажир не вышел',
  'no_driver' => 'Нет подходящих машин',
  'queue_exhausted' => 'Никто из доступных водителей не принял заказ',
  'arrival_check' => 'Диспетчер проверяет прибытие',
  'no_show_check' => 'Диспетчер проверяет сообщение о неявке',
  'breakdown' =>
    pending
        ? 'Диспетчер проверяет сообщение о поломке'
        : 'Диспетчер подтвердил поломку машины',
  'unavailable' => 'Диспетчер подтвердил недоступность водителя',
  'routing_error' => 'Диспетчер проверяет доступность маршрута',
  'completed' => 'Водитель подтвердил оплату наличными',
  _ => code,
};

class AssignmentTimes extends StatelessWidget {
  const AssignmentTimes(this.assignment, {super.key});
  final Json assignment;

  @override
  Widget build(BuildContext context) {
    final agreed = assignment['assigned_at'];
    final current = assignment['current_since'];
    if (agreed == null) return const SizedBox.shrink();
    return Padding(
      padding: const EdgeInsets.only(top: 6),
      child: Text(
        [
          'Согласие в ${moscowTime(agreed)}',
          if (current != null) 'Начало подачи в ${moscowTime(current)}',
        ].join('\n'),
        style: Theme.of(context).textTheme.bodySmall,
      ),
    );
  }
}

class TripAddresses extends StatelessWidget {
  const TripAddresses(this.trip, {super.key});
  final Json trip;
  @override
  Widget build(BuildContext context) => Column(
    crossAxisAlignment: CrossAxisAlignment.stretch,
    children: [
      for (final entry in const {'pickup': 'А', 'dropoff': 'Б'}.entries)
        Padding(
          padding: const EdgeInsets.symmetric(vertical: 4),
          child: Row(
            crossAxisAlignment: CrossAxisAlignment.start,
            children: [
              CircleAvatar(
                radius: 13,
                backgroundColor: entry.key == 'pickup'
                    ? TaxiColors.blue
                    : TaxiColors.green,
                foregroundColor: Colors.white,
                child: Text(entry.value, textScaler: TextScaler.noScaling),
              ),
              const SizedBox(width: 8),
              Expanded(child: Text(trip[entry.key]['display_address'])),
            ],
          ),
        ),
    ],
  );
}

class TravelStats extends StatelessWidget {
  const TravelStats(this.trip, {super.key});
  final Json trip;
  @override
  Widget build(BuildContext context) => Wrap(
    runSpacing: 8,
    spacing: 16,
    children: [
      Text(
        distance(trip['distance_m']),
        style: Theme.of(context).textTheme.titleMedium,
      ),
      Text(
        '${minutes(trip['duration_s'])} в пути',
        style: Theme.of(context).textTheme.titleMedium,
      ),
    ],
  );
}
