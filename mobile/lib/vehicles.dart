import 'package:material_ui/material_ui.dart';

import 'api.dart';
import 'rides.dart';
import 'theme.dart';
import 'trip.dart';

class ReviewStatus extends StatelessWidget {
  const ReviewStatus(this.review, {super.key});
  final Json? review;
  @override
  Widget build(BuildContext context) {
    final status = review?['review_status'];
    return Notice(
      switch (status) {
        'approved' => 'Допущен',
        'pending' => 'На проверке',
        'rejected' => 'Отказ. ${review!['rejection_reason']}',
        _ => 'Заявка не подавалась',
      },
      color: switch (status) {
        'approved' => TaxiColors.green,
        'rejected' => TaxiColors.red,
        'pending' => TaxiColors.amber,
        _ => TaxiColors.muted,
      },
    );
  }
}

class DriverNotices extends StatelessWidget {
  const DriverNotices(this.rides, {super.key});
  final Rides rides;

  @override
  Widget build(BuildContext context) {
    final path = rides.session.pendingDriver;
    final intent = path == null ? null : rides.session.pending(path);
    final data = intent?['body'] as Json?;
    final number = intent?['order_id'];
    final label = switch (path?.split('/').last) {
      'open' => 'открытие смены на машине № ${data?['expected_vehicle_id']}',
      'close' => 'закрытие смены № ${data?['shift_no']}',
      'availability' => 'изменение приёма в смене № ${data?['shift_no']}',
      'vehicles' || 'resubmit' => 'подачу машины ${data?['plate']}',
      'selected-vehicle' => 'выбор машины № ${data?['vehicle_id']}',
      'accept' => 'принятие предложения',
      'decline' => 'отказ от предложения',
      'arrive' => 'прибытие',
      'start' => 'посадку',
      'complete' => 'высадку',
      'breakdown' => 'сообщение о поломке',
      'no-show' => 'сообщение о неявке',
      _ => 'заявку водителя',
    };
    return Column(
      crossAxisAlignment: CrossAxisAlignment.stretch,
      children: [
        if (rides.driverError != null) ...[
          const Notice('Состояние смены устарело. Действия приостановлены.'),
          gap8,
          Failure(rides.driverError!, rides.sync),
          gap12,
        ],
        if (rides.vehiclesError != null) ...[
          Failure(rides.vehiclesError!, rides.loadVehicles),
          gap12,
        ],
        if (rides.driverBusy || rides.loadingVehicles) ...[
          const LinearProgressIndicator(),
          gap12,
        ],
        if (rides.commandError != null) ...[
          Notice(rides.commandError!.message, color: TaxiColors.red),
          gap12,
        ],
        if (path != null && !rides.driverBusy) ...[
          const Notice(
            'Не удалось получить ответ. Будет повторена только исходная команда.',
          ),
          gap8,
          OutlinedButton(
            onPressed: rides.available ? rides.retryDriver : null,
            child: Text(
              number == null
                  ? 'Повторить $label'
                  : 'Повторить $label · заказ № $number',
            ),
          ),
          gap12,
        ],
      ],
    );
  }
}

class Vehicles extends StatelessWidget {
  const Vehicles(this.rides, {super.key});
  final Rides rides;

  Future<void> _submit(BuildContext context, [Json? current]) async {
    final id = current?['vehicle_id'];
    final fields = {
      'plate': 'Госномер с регионом',
      'make': 'Марка',
      'model': 'Модель',
      'color': 'Цвет',
    };
    final body = <String, String>{
      for (final key in fields.keys) key: current?[key] ?? '',
    };
    bool valid() =>
        rides.driverReady &&
        (id == null ||
            !rides.onShift &&
                rides.vehicles.any(
                  (v) =>
                      v['vehicle_id'] == id && v['review_status'] == 'rejected',
                ));
    final yes = await confirm(
      context,
      title: current == null
          ? 'Добавить автомобиль'
          : 'Исправить ${current['plate']}',
      description: 'Укажите тестовые данные. Пример номера — А001АА62.',
      input: Column(
        mainAxisSize: MainAxisSize.min,
        children: [
          for (final entry in fields.entries) ...[
            TextFormField(
              key: ValueKey(entry.key),
              initialValue: body[entry.key],
              textCapitalization: entry.key == 'plate'
                  ? TextCapitalization.characters
                  : TextCapitalization.words,
              decoration: InputDecoration(labelText: entry.value),
              onChanged: (text) => body[entry.key] = text.trim(),
            ),
            gap12,
          ],
        ],
      ),
      action: 'Отправить на проверку',
      watch: rides,
      valid: valid,
    );
    if (yes) {
      await rides.driverCommand(
        id == null ? '/driver/vehicles' : '/driver/vehicles/$id/resubmit',
        body: body,
      );
    }
  }

  @override
  Widget build(BuildContext context) {
    final ready =
        rides.driverReady &&
        !rides.loadingVehicles &&
        rides.vehiclesError == null;
    return TaxiList([
      DriverNotices(rides),
      Text('Автомобили', style: Theme.of(context).textTheme.titleLarge),
      gap12,
      if (rides.onShift) ...[
        const Notice(
          'Сменить машину или исправить заявку можно после закрытия смены.',
        ),
        gap12,
      ],
      if (rides.vehicles.isEmpty &&
          !rides.loadingVehicles &&
          rides.vehiclesError == null) ...[
        const Text('Машины ещё не добавлены.'),
        gap16,
      ],
      for (final car in rides.vehicles) ...[
        Panel([
          Text(car['plate'], style: Theme.of(context).textTheme.titleLarge),
          gap8,
          Text(carLabel(car)),
          gap12,
          ReviewStatus(car),
          gap8,
          Text(
            car['is_serviceable'] ? 'Исправен' : 'Неисправен',
            style: TextStyle(
              color: car['is_serviceable'] ? TaxiColors.green : TaxiColors.red,
            ),
          ),
          if (car['vehicle_id'] == rides.shift?['selected_vehicle_id']) ...[
            gap8,
            const Notice(
              'Выбран для смены',
              color: TaxiColors.green,
              icon: Icons.check_circle_outline,
            ),
          ] else if (!rides.onShift &&
              car['review_status'] == 'approved' &&
              car['is_serviceable']) ...[
            gap12,
            OutlinedButton(
              onPressed: ready
                  ? () => rides.driverCommand(
                      '/driver/selected-vehicle',
                      method: 'PUT',
                      body: {'vehicle_id': car['vehicle_id']},
                    )
                  : null,
              child: Text('Выбрать ${car['plate']}'),
            ),
          ],
          if (!rides.onShift && car['review_status'] == 'rejected') ...[
            gap12,
            OutlinedButton(
              onPressed: ready ? () => _submit(context, car) : null,
              child: const Text('Исправить заявку'),
            ),
          ],
        ]),
        gap12,
      ],
      FilledButton(
        onPressed: ready ? () => _submit(context) : null,
        child: const Text('Добавить автомобиль'),
      ),
      gap8,
      OutlinedButton(
        onPressed: rides.loadingVehicles ? null : rides.loadVehicles,
        child: const Text('Обновить список'),
      ),
    ]);
  }
}
