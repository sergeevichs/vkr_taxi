import 'dart:async';

import 'package:flutter_test/flutter_test.dart';
import 'package:kasimov_taxi/api.dart';
import 'package:kasimov_taxi/home.dart';
import 'package:kasimov_taxi/rides.dart';
import 'package:kasimov_taxi/theme.dart';
import 'package:material_ui/material_ui.dart';

import 'capture.dart';
import 'support.dart';

const car = {
  'assignment_id': 502,
  'kind': 'next',
  'assigned_at': '2026-01-01T09:55:20Z',
  'driver_name': 'Сергей',
  'plate': 'А001АА62',
  'color': 'Белый',
  'make': 'Лада',
  'model': 'Гранта',
  'pickup_eta_s': 180,
  'eta_updated_at': serverTime,
  'arrived_at': serverTime,
};

Json snapshot(
  String status, {
  int id = 102,
  int version = 7,
  Json? assignment,
  String? reason,
  bool cancel = false,
}) => {
  ...order(id: id, status: status, version: version, assignment: assignment),
  'finish_reason': reason,
  'allowed_actions': [if (cancel) 'cancel'],
};

void main() {
  TestWidgetsFlutterBinding.ensureInitialized();
  setUpAll(loadFonts);
  late Rides rides;
  late Stand api;
  Future<void> start(WidgetTester t, Json? current) async {
    sizeScreen(t, 360, 810);
    api = Stand()
      ..active = current
      ..webSocket = true;
    rides = Rides(await enter(api, MemoryVault()));
    await rides.start();
    await t.pumpWidget(
      MaterialApp(
        theme: taxiTheme(),
        debugShowCheckedModeBanner: false,
        home: Home(rides),
        builder: (_, child) => RepaintBoundary(key: screenKey, child: child),
      ),
    );
    await t.pumpAndSettle();
  }

  Future<void> end(WidgetTester t) async {
    await t.pumpWidget(const SizedBox());
    rides.dispose();
    api.close();
  }

  for (final row in [
    ('searching', 'Ищем машину', true, null, null),
    ('waiting', 'Ожидает освобождения', true, car, null),
    (
      'en_route',
      'Машина едет к вам',
      true,
      {
        ...car,
        'kind': 'current',
        'current_since': '2026-01-01T09:58:30Z',
        'pickup_eta_s': null,
      },
      null,
    ),
    ('arrived', 'Машина прибыла', true, car, null),
    ('in_trip', 'В поездке', false, car, null),
    ('completed', 'Поездка завершена', false, car, 'completed'),
    ('cancelled', 'Заказ отменён', false, null, 'passenger_cancelled'),
    ('unfulfilled', 'Машину найти не удалось', false, null, 'no_driver'),
    ('interrupted', 'Поездка прервана', false, car, 'breakdown'),
  ]) {
    testWidgets('T11-02 · ${row.$1}', (t) async {
      final data = snapshot(
        row.$1,
        assignment: row.$4,
        reason: row.$5,
        cancel: row.$3,
      );
      await start(t, data);
      expect(find.text('Заказ № 102'), findsOneWidget);
      expect(find.text(row.$2), findsOneWidget);
      expect(find.text('Согласовано · 175 ₽'), findsOneWidget);
      expect(
        find.text('Отменить заказ № 102'),
        row.$3 ? findsOneWidget : findsNothing,
      );
      expect(
        find.text('А001АА62'),
        row.$4 != null ? findsOneWidget : findsNothing,
      );
      expect(
        find.text('Новая поездка'),
        row.$5 != null ? findsOneWidget : findsNothing,
      );
      if (row.$1 == 'waiting') {
        expect(find.text('Согласие в 12:55:20'), findsOneWidget);
        expect(find.textContaining('Начало подачи'), findsNothing);
        expect(
          find.textContaining('Подача ≈ 3 мин · расчёт в 13:00:00'),
          findsOneWidget,
        );
        await capture(t, 'waiting');
      }
      if (row.$1 == 'en_route') {
        expect(
          find.text('Согласие в 12:55:20\nНачало подачи в 12:58:30'),
          findsOneWidget,
        );
        expect(find.text('Уточняем время подачи'), findsOneWidget);
      }
      if (row.$1 == 'interrupted') {
        expect(find.text('Факт оплаты не подтверждён'), findsOneWidget);
        expect(
          find.text('Диспетчер подтвердил поломку машины'),
          findsOneWidget,
        );
      }
      await end(t);
    });
  }

  testWidgets(
    'G13 · повторный поиск сохраняет условия, заменяет машину и действия',
    (t) async {
      await start(t, snapshot('waiting', assignment: car, cancel: true));
      api.active = {
        ...snapshot('searching', version: 8, cancel: true),
        'dispatcher_reason': 'routing_error',
      };
      await rides.sync();
      await t.pumpAndSettle();
      expect(find.text('А001АА62'), findsNothing);
      expect(find.text('Ищем машину'), findsOneWidget);
      expect(
        find.text('Диспетчер проверяет доступность маршрута'),
        findsOneWidget,
      );
      expect(find.text('Согласовано · 175 ₽'), findsOneWidget);
      await capture(t, 'search-again');
      api.active = snapshot(
        'en_route',
        version: 9,
        assignment: {
          ...car,
          'assignment_id': 503,
          'plate': 'М002ММ62',
          'kind': 'current',
        },
      );
      await rides.sync();
      await t.pumpAndSettle();
      expect(find.text('М002ММ62'), findsOneWidget);
      expect(find.text('А001АА62'), findsNothing);
      expect(find.text('Отменить заказ № 102'), findsNothing);
      await end(t);
    },
  );

  testWidgets('М13 · диалог закрывается, когда активен другой заказ', (
    t,
  ) async {
    await start(t, snapshot('waiting', assignment: car, cancel: true));
    await tapText(t, 'Отменить заказ № 102');
    expect(find.text('Да, отменить № 102'), findsOneWidget);
    api.replies['/orders/102'] = (_) =>
        snapshot('completed', version: 8, reason: 'completed');
    api.active = snapshot('searching', id: 103, cancel: true);
    await rides.sync();
    await t.pumpAndSettle();
    expect(find.text('Да, отменить № 102'), findsNothing);
    expect(find.text('Отменить заказ № 103'), findsOneWidget);
    expect(api.to('/orders/102/cancel'), isEmpty);
    expect(api.to('/orders/103/cancel'), isEmpty);
    await end(t);
  });

  testWidgets(
    'М13 · подтверждение относится к номеру, на повтор двойного нажатия нет команды',
    (t) async {
      await start(t, snapshot('searching', cancel: true));
      final delayed = Completer<Json>();
      api.replies['/orders/102/cancel'] = (_) => delayed.future;
      await tapText(t, 'Отменить заказ № 102');
      await tapText(t, 'Да, отменить № 102');
      await t.tap(find.text('Отменить заказ № 102'));
      final call = api.to('/orders/102/cancel').single;
      expect(call.key, isNotNull);
      expect(call.body, isNull);
      api.replies['/orders/102'] = (_) =>
          snapshot('cancelled', version: 8, reason: 'passenger_cancelled');
      api.active = null;
      delayed.complete({'order_id': 102, 'status': 'cancelled', 'version': 8});
      await t.pumpAndSettle();
      await tapText(t, 'Новая поездка');
      expect(find.text('Откуда'), findsOneWidget);
      expect(find.text('Заказ № 102'), findsNothing);
      await end(t);
    },
  );

  testWidgets('М12 · курсор, конечный исход и просмотр без команд', (t) async {
    await start(t, null);
    final old = snapshot('cancelled', id: 100, reason: 'no_show');
    api.replies['/orders'] = (c) => c.query?['cursor'] == null
        ? {
            'items': [snapshot('completed', reason: 'completed')],
            'next_cursor': 'older',
          }
        : {
            'items': [old],
          };
    api.replies['/orders/100'] = (_) => old;
    await tapText(t, 'История');
    await tapText(t, 'Показать ещё');
    expect(api.to('/orders').last.query, {'cursor': 'older'});
    await tapText(t, 'Заказ № 100');
    expect(find.text('Пассажир не вышел'), findsOneWidget);
    expect(find.text('Факт оплаты не подтверждён'), findsOneWidget);
    expect(find.text('Новая поездка'), findsNothing);
    expect(find.textContaining('Отменить заказ'), findsNothing);
    await end(t);
  });
}
