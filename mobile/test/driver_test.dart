import 'dart:async';

import 'package:flutter_test/flutter_test.dart';
import 'package:kasimov_taxi/api.dart';
import 'package:kasimov_taxi/home.dart';
import 'package:kasimov_taxi/rides.dart';
import 'package:kasimov_taxi/theme.dart';
import 'package:material_ui/material_ui.dart';

import 'capture.dart';
import 'device.dart';
import 'support.dart';

const car = {
  'vehicle_id': 31,
  'plate': 'А001АА62',
  'make': 'Лада',
  'model': 'Гранта',
  'color': 'Белый',
  'review_status': 'approved',
  'is_serviceable': true,
  'submission_no': 1,
};
Json job({
  int id = 101,
  int assignment = 501,
  String status = 'in_trip',
  List<String> actions = const ['complete', 'breakdown'],
  String? review,
  String? wait,
}) => {
  ...order(id: id, status: status, version: 4),
  'assignment_id': assignment,
  'kind': status == 'waiting' ? 'next' : 'current',
  'assigned_at': '2026-01-01T09:55:20Z',
  'current_since': status == 'waiting' ? null : '2026-01-01T09:58:30Z',
  'vehicle_id': 31,
  'allowed_actions': actions,
  'dispatcher_reason': review,
  'no_show_available_at': wait,
};
Json nextJob() => job(id: 102, assignment: 502, status: 'waiting', actions: []);
Json promoted() => job(
  id: 102,
  assignment: 502,
  status: 'en_route',
  actions: ['arrive', 'breakdown'],
);
Json offer({
  int id = 102,
  int number = 301,
  String end = '2026-01-01T10:00:15Z',
}) => {
  ...order(id: id, version: 2),
  'offer_id': number,
  'expires_at': end,
  'pickup_eta_s': 180,
};
Json shift({
  Json? current,
  Json? following,
  Json? suggested,
  bool closing = false,
  bool accepting = true,
  String time = serverTime,
}) => {
  'shift_no': 5,
  'shift_state': closing ? 'closing' : 'open',
  'server_time': time,
  'current': current,
  'next': following,
  'offer': suggested,
  'position_source': 'simulator',
  'has_contact': true,
  'position_status': 'usable',
  'selected_vehicle_id': 31,
  'accepts_offers': accepting,
  'last_message_no': 50,
  'last_measured_at': serverTime,
};

void main() {
  TestWidgetsFlutterBinding.ensureInitialized();
  setUpAll(loadFonts);
  late Rides rides;
  late Stand api;
  late Device device;
  late List<Json> vehicles;
  Future<void> start(
    WidgetTester t,
    Json state, {
    bool driver = true,
    Json? user,
    double width = 360,
    double scale = 1,
  }) async {
    sizeScreen(t, width, 860);
    device = Device();
    api = Stand(user: user ?? account(approved: driver))
      ..webSocket = true
      ..state = state;
    vehicles = [car];
    api.replies['/driver/vehicles'] = (c) => {'items': vehicles};
    final session = await enter(api, MemoryVault());
    await session.setDriver(driver);
    rides = Rides(session);
    await rides.start();
    await t.pumpWidget(
      MaterialApp(
        theme: taxiTheme(),
        debugShowCheckedModeBanner: false,
        home: Home(rides, location: device),
        builder: (context, child) => MediaQuery(
          data: MediaQuery.of(context)
              .copyWith(textScaler: TextScaler.linear(scale)),
          child: RepaintBoundary(key: screenKey, child: child),
        ),
      ),
    );
    await t.pumpAndSettle();
  }

  Future<void> end(WidgetTester t) async {
    await t.pumpWidget(const SizedBox());
    rides.dispose();
    api.close();
    unawaited(device.events.close());
  }

  Future<void> update(WidgetTester t, Json data) async {
    api.state = data;
    await rides.sync();
    await t.pumpAndSettle();
  }

  for (final driver in [false, true]) {
    final role = driver ? 'Водитель' : 'Пассажир';
    testWidgets('S15 · $role видит режим стенда до начала движения', (t) async {
      await start(t, {
        ...closedShift(),
        'selected_vehicle_id': 31,
      }, driver: driver);
      expect(find.text(role), findsOneWidget);
      const demo = bool.fromEnvironment('MODEL_MOVEMENT');
      const fast = bool.fromEnvironment('ACCELERATED');
      expect(
        find.textContaining('Модельное движение'),
        demo ? findsOneWidget : findsNothing,
      );
      expect(
        find.textContaining('· ускорено'),
        fast ? findsOneWidget : findsNothing,
      );
      if (driver) {
        expect(
          find.text('Открыть смену'),
          demo ? findsNothing : findsOneWidget,
        );
        expect(
          find.textContaining('открывает симулятор'),
          demo ? findsOneWidget : findsNothing,
        );
        expect(device.checks, isEmpty);
      }
      await end(t);
    });
  }

  testWidgets(
    'М14–М15 · отказ с длинным объяснением, исправление, ожидание и допуск',
    (t) async {
      await start(t, closedShift(), driver: false, width: 320, scale: 2);
      await tapText(t, 'Профиль');
      const submit = '/driver/profile/submit';
      api.replies[submit] = (c) {
        api.me = {
          ...api.me,
          'driver_review_status': 'pending',
          'name': c.body!['name'],
        };
        return {'review_status': 'pending'};
      };
      await tapText(t, 'Подать заявку водителя');
      await tapText(t, 'Отправить на проверку');
      expect(api.to(submit).single.body, {'name': 'Участник 1'});
      expect(find.text('На проверке'), findsOneWidget);
      expect(find.text('Подать заявку водителя'), findsNothing);
      api.me = {...api.me, 'driver_review_status': 'rejected'};
      const why =
          'Исправьте имя водителя в заявке и проверьте, что в тестовые данные не попала опечатка.';
      api.replies['/driver/profile'] = (_) => {
        'profile': {'review_status': 'rejected', 'rejection_reason': why},
      };
      await tapText(t, 'Обновить профиль');
      expect(find.textContaining(why), findsOneWidget);
      api.replies.remove('/driver/profile');
      await tapText(t, 'Исправить имя и подать снова');
      await t.enterText(find.byType(TextFormField), 'Иван');
      await tapText(t, 'Отправить на проверку');
      expect(api.to(submit).last.body, {'name': 'Иван'});
      expect(api.to(submit).last.key, isNot(api.to(submit).first.key));
      api.me = {...api.me, 'driver_review_status': 'approved'};
      await tapText(t, 'Обновить профиль');
      await tapText(t, 'Стать водителем');
      expect(find.text('Смена закрыта'), findsOneWidget);
      expect(device.checks, isEmpty);
      await end(t);
    },
  );

  testWidgets(
    'М15 · после одновременной отправки с другого телефона перечитываем допуск',
    (t) async {
      await start(t, closedShift(), driver: false);
      await tapText(t, 'Профиль');
      api.replies['/driver/profile/submit'] = (_) {
        api.me = {...api.me, 'driver_review_status': 'pending'};
        throw const Problem(
          'review_conflict',
          'Заявка уже подана',
          status: 409,
        );
      };
      await tapText(t, 'Подать заявку водителя');
      await tapText(t, 'Отправить на проверку');
      expect(find.text('На проверке'), findsOneWidget);
      expect(find.text('Подать заявку водителя'), findsNothing);
      expect(find.text('Заявка уже подана'), findsOneWidget);
      await end(t);
    },
  );

  testWidgets(
    'G11 · после отклонения поломки приём можно вернуть на той же машине',
    (t) async {
      await start(t, shift(current: job()));
      final before = api.to('/driver/vehicles').length;
      vehicles = [
        {...car, 'is_serviceable': false},
      ];
      await update(
        t,
        shift(
          current: job(actions: [], review: 'breakdown'),
          accepting: false,
        ),
      );
      FilledButton toggle() => t.widget<FilledButton>(
        find.widgetWithText(FilledButton, 'Включить приём'),
      );
      expect(toggle().onPressed, isNull);
      vehicles = [car];
      await update(t, shift(current: job(), accepting: false));
      expect(toggle().onPressed, isNotNull);
      await rides.sync();
      expect(api.to('/driver/vehicles'), hasLength(before + 2));
      expect(api.to('/driver/shift/availability'), isEmpty);
      await end(t);
    },
  );

  testWidgets(
    'М16–М19 · добавить, исправить отказ, раздельные допуск и исправность, выбор',
    (t) async {
      await start(t, closedShift());
      vehicles = [];
      const list = '/driver/vehicles';
      api.replies[list] = (c) {
        if (c.method == 'GET') return {'items': vehicles};
        final row = {...car, ...c.body!, 'review_status': 'pending'};
        vehicles = [row];
        return row;
      };
      await tapText(t, 'Автомобили');
      await tapText(t, 'Добавить автомобиль');
      for (final key in ['plate', 'make', 'model', 'color']) {
        await t.enterText(find.byKey(ValueKey(key)), car[key] as String);
      }
      await tapText(t, 'Отправить на проверку');
      expect(api.to(list).where((r) => r.method == 'POST').single.body, {
        'plate': 'А001АА62',
        'model': 'Гранта',
        'make': 'Лада',
        'color': 'Белый',
      });
      expect(find.text('На проверке'), findsOneWidget);
      expect(find.text('Выбрать А001АА62'), findsNothing);
      vehicles = [
        {
          ...car,
          'review_status': 'rejected',
          'rejection_reason': 'Уточните цвет',
        },
      ];
      await tapText(t, 'Обновить список');
      const retry = '/driver/vehicles/31/resubmit';
      api.replies[retry] = (c) {
        vehicles = [
          {...car, 'is_serviceable': false},
        ];
        return vehicles.first;
      };
      await tapText(t, 'Исправить заявку');
      await t.enterText(find.byKey(const ValueKey('color')), 'Синий');
      await tapText(t, 'Отправить на проверку');
      expect(api.to(retry).single.body?['color'], 'Синий');
      expect(find.text('Неисправен'), findsOneWidget);
      expect(find.text('Допущен'), findsOneWidget);
      expect(find.text('Выбрать А001АА62'), findsNothing);
      vehicles = [car];
      await tapText(t, 'Обновить список');
      const select = '/driver/selected-vehicle';
      api.replies[select] = (c) {
        api.state = {...closedShift(), 'selected_vehicle_id': 31};
        return {'selected_vehicle_id': 31};
      };
      await tapText(t, 'Выбрать А001АА62');
      expect(api.to(select).single.method, 'PUT');
      expect(api.to(select).single.body, {'vehicle_id': 31});
      expect(find.text('Выбран для смены'), findsOneWidget);
      await end(t);
    },
  );

  testWidgets(
    'М20–М22 · проверка снимка, геолокация Android, приём и закрытие с обязательствами',
    (t) async {
      final initial = {
        ...closedShift(),
        'selected_vehicle_id': 31,
        'shift_no': 4,
      };
      await start(t, initial);
      expect(find.text('Источник · геолокация Android'), findsOneWidget);
      const open = '/driver/shift/open';
      api.state = {...initial, 'shift_no': 5};
      await tapText(t, 'Открыть смену');
      expect(api.to(open), isEmpty);
      expect(find.text(Problem.changed.message), findsOneWidget);
      await update(t, initial);
      api.replies[open] = (c) {
        api.state = {
          ...shift(accepting: false),
          'position_source': 'device',
          'can_send_position': true,
        };
        return api.state;
      };
      await tapText(t, 'Открыть смену');
      await t.tap(
        find.descendant(
          of: find.byType(AlertDialog),
          matching: find.text('Открыть смену'),
        ),
      );
      await t.pumpAndSettle();
      expect(api.to(open).single.body, {
        'position_source': 'device',
        'expected_vehicle_id': 31,
        'expected_shift_no': 4,
      });
      expect(device.checks, [true, false]);
      expect(find.text('Источник · это устройство'), findsOneWidget);
      const accept = '/driver/shift/availability';
      api.replies[accept] = (c) {
        api.state = {...api.state, 'accepts_offers': c.body!['accepts_offers']};
        return api.state;
      };
      await tapText(t, 'Включить приём');
      await tapText(t, 'Остановить приём');
      expect(api.to(accept).map((c) => c.body), [
        {'shift_no': 5, 'accepts_offers': true},
        {'shift_no': 5, 'accepts_offers': false},
      ]);
      expect(api.to(accept).every((c) => c.method == 'PUT'), isTrue);
      await update(t, shift(current: job(), following: nextJob()));
      const close = '/driver/shift/close';
      api.replies[close] = (c) {
        api.state = shift(
          current: job(),
          following: nextJob(),
          closing: true,
          accepting: false,
        );
        return api.state;
      };
      await tapText(t, 'Завершить смену');
      await t.tap(
        find.descendant(
          of: find.byType(AlertDialog),
          matching: find.text('Завершить смену'),
        ),
      );
      await t.pumpAndSettle();
      expect(api.to(close).single.body, {'shift_no': 5});
      expect(find.text('Завершение смены № 5'), findsOneWidget);
      expect(find.text('Включить приём'), findsNothing);
      expect(find.text('Следующий заказ № 102'), findsOneWidget);
      await end(t);
    },
  );

  testWidgets(
    'V04 А, T11-04 · согласие на следующий, высадка и подача без повторного согласия',
    (t) async {
      await start(t, shift(current: job(), suggested: offer()));
      expect(find.text('Модельное движение'), findsOneWidget);
      expect(find.text('Текущий заказ № 101'), findsOneWidget);
      expect(find.text('Предложение № 102'), findsWidgets);
      await capture(t, 'offer');
      const accept = '/driver/offers/301/accept';
      api.replies[accept] = (c) {
        api.state = shift(current: job(), following: nextJob());
        return {'order_id': 102, 'assignment_id': 502, 'kind': 'next'};
      };
      await tapText(t, 'Принять № 102');
      expect(api.to(accept).single.body, isNull);
      expect(find.text('Следующий заказ № 102'), findsOneWidget);
      expect(find.textContaining('Осталось'), findsNothing);
      expect(find.text('Согласие в 12:55:20'), findsOneWidget);
      expect(find.text('Я прибыл № 102'), findsNothing);
      await capture(t, 'next');
      const complete = '/driver/assignments/501/complete';
      api.replies[complete] = (c) {
        api.state = shift(current: promoted());
        return {'order_id': 101, 'status': 'completed'};
      };
      await tapText(t, 'Завершить поездку № 101');
      await tapText(t, 'Деньги получены, завершить № 101');
      expect(api.to(complete).single.body, {'cash_received': true});
      expect(find.text('Я прибыл № 102'), findsOneWidget);
      expect(
        find.text('Согласие в 12:55:20\nНачало подачи в 12:58:30'),
        findsOneWidget,
      );
      expect(find.text('Текущий заказ № 101'), findsNothing);
      expect(api.to(accept), hasLength(1));
      expect(device.checks, isEmpty);
      await capture(t, 'current');
      await end(t);
    },
  );

  testWidgets('S12 · доступность подтверждения на узком экране с клавиатурой', (
    t,
  ) async {
    await start(t, shift(current: job()), width: 320, scale: 2);
    await tapText(t, 'Поломка · заказ № 101');
    sizeScreen(t, 320, 700, keyboard: 246);
    await t.pumpAndSettle();
    await t.ensureVisible(find.byType(TextField));
    await t.enterText(find.byType(TextField), 'Проверить колесо');
    await t.pumpAndSettle();
    expect(t.takeException(), isNull);
    final report = find.text('Сообщить о поломке № 101');
    await t.ensureVisible(report);
    await t.pumpAndSettle();
    expect(report.hitTestable(), findsOneWidget);
    sizeScreen(t, 680, 320);
    await t.pumpAndSettle();
    expect(t.takeException(), isNull);
    await tapText(t, 'Назад');
    expect(api.to('/driver/assignments/501/breakdown'), isEmpty);
    await end(t);
  });
  testWidgets(
    'T11-04 · обе карточки достижимы с крупным шрифтом после поворота',
    (t) async {
      await start(
        t,
        shift(current: job(), suggested: offer()),
        width: 320,
        scale: 2,
      );
      for (final (width, height) in [(320.0, 680.0), (680.0, 320.0)]) {
        sizeScreen(t, width, height);
        await t.pumpAndSettle();
        await t.tap(find.text('Предложение № 102').first);
        await t.pumpAndSettle();
        expect(find.text('Предложение № 102').hitTestable(), findsNWidgets(2));
        await tapText(t, 'Текущий № 101');
        expect(find.text('Текущий заказ № 101').hitTestable(), findsOneWidget);
        expect(api.to('/driver/offers/301/accept'), isEmpty);
      }
      await end(t);
    },
  );
  testWidgets(
    'T11-04 · при обрыве повтор указывает прежний номер и сохраняет ключ М26',
    (t) async {
      await start(t, shift(current: job(), suggested: offer()));
      const accept = '/driver/offers/301/accept';
      api.replies[accept] = (_) {
        api.state = shift(
          current: job(),
          suggested: offer(id: 103, number: 302),
        );
        throw Problem.offline;
      };
      await tapText(t, 'Принять № 102');
      const retry = 'Повторить принятие предложения · заказ № 102';
      expect(find.text(retry), findsOneWidget);
      final next = find.widgetWithText(FilledButton, 'Принять № 103');
      expect(t.widget<FilledButton>(next).onPressed, isNull);
      api.replies[accept] = (_) => throw const Problem(
        'offer_closed',
        'Предложение уже закрыто',
        status: 409,
      );
      await tapText(t, retry);
      final calls = api.to(accept);
      expect(calls, hasLength(2));
      expect(calls.first.key, isNotNull);
      expect(calls.last.key, calls.first.key);
      expect(calls.last.body, isNull);
      expect(api.to('/driver/offers/302/accept'), isEmpty);
      expect(find.text(retry), findsNothing);
      expect(t.widget<FilledButton>(next).onPressed, isNotNull);
      await end(t);
    },
  );

  testWidgets(
    'T11-04 · ответ с задержкой, двойное нажатие, новое предложение и диалог снятого назначения',
    (t) async {
      await start(t, shift(current: job(), suggested: offer()));
      const accept = '/driver/offers/301/accept';
      final delayed = Completer<Json>();
      api.replies[accept] = (_) => delayed.future;
      final target = find.widgetWithText(FilledButton, 'Принять № 102');
      await t.ensureVisible(target);
      await t.pumpAndSettle();
      final stale = t.widget<FilledButton>(target).onPressed!;
      stale();
      stale();
      await t.pump();
      expect(t.widget<FilledButton>(target).onPressed, isNull);
      expect(
        t
            .widget<OutlinedButton>(
              find.widgetWithText(OutlinedButton, 'Отказаться от № 102'),
            )
            .onPressed,
        isNull,
      );
      api.state = shift(current: job(), suggested: offer(id: 103, number: 302));
      delayed.completeError(
        const Problem('offer_closed', 'Предложение закрыто', status: 409),
      );
      await t.pumpAndSettle();
      stale();
      await t.pump();
      expect(api.to(accept), hasLength(1));
      expect(api.to('/driver/offers/302/accept'), isEmpty);
      const decline = '/driver/offers/302/decline';
      api.replies[decline] = (_) {
        api.state = shift(current: job(), following: nextJob());
        return {'outcome': 'declined'};
      };
      await tapText(t, 'Отказаться от № 103');
      expect(api.to(decline), hasLength(1));
      await tapText(t, 'Завершить поездку № 101');
      await update(t, shift(current: promoted()));
      expect(find.byType(AlertDialog), findsNothing);
      expect(api.to('/driver/assignments/501/complete'), isEmpty);
      await end(t);
    },
  );

  testWidgets(
    'T10-05 · исторический ответ next не заменяет фактический current',
    (t) async {
      await start(t, shift(suggested: offer()));
      api.replies['/driver/offers/301/accept'] = (_) {
        api.state = shift(current: promoted());
        return {'order_id': 102, 'assignment_id': 502, 'kind': 'next'};
      };
      await tapText(t, 'Принять № 102');
      expect(find.text('Я прибыл № 102'), findsOneWidget);
      expect(find.text('Следующий заказ № 102'), findsNothing);
      await end(t);
    },
  );

  testWidgets(
    'V04 Б · отмена следующего и истечение предложения при возврате',
    (t) async {
      await start(
        t,
        shift(current: job(), following: nextJob()),
        width: 320,
        scale: 2,
      );
      await update(t, shift(current: job()));
      expect(find.text('Следующий заказ № 102'), findsNothing);
      expect(find.text('Текущий заказ № 101'), findsOneWidget);
      await update(
        t,
        shift(current: job(), suggested: offer(id: 103, number: 302)),
      );
      rides.pause();
      await t.pump(const Duration(seconds: 7));
      api.state = shift(
        current: job(),
        suggested: offer(id: 103, number: 302),
        time: '2026-01-01T10:00:12Z',
      );
      await rides.start();
      await t.pumpAndSettle();
      expect(find.textContaining('Осталось 3 с'), findsOneWidget);
      await update(
        t,
        shift(
          current: job(),
          suggested: offer(id: 103, number: 302, end: '2026-01-01T10:00:13Z'),
          time: '2026-01-01T10:00:13Z',
        ),
      );
      expect(find.text('Принять № 103'), findsNothing);
      expect(
        find.textContaining('Срок предложения № 103 истёк'),
        findsOneWidget,
      );
      expect(t.takeException(), isNull);
      await end(t);
    },
  );

  testWidgets('М28–М29 · проверка прибытия и подтверждение адреса до посадки', (
    t,
  ) async {
    await start(t, shift(current: promoted()));
    const arrive = '/driver/assignments/502/arrive';
    api.replies[arrive] = (_) {
      api.state = shift(
        current: {
          ...promoted(),
          'version': 5,
          'allowed_actions': ['breakdown'],
          'dispatcher_reason': 'arrival_check',
        },
      );
      return {'result': 'review_requested'};
    };
    await tapText(t, 'Я прибыл № 102');
    expect(find.textContaining('Диспетчер проверяет прибытие'), findsOneWidget);
    expect(find.text('Начать поездку № 102'), findsNothing);
    final arrived = {
      ...promoted(),
      'version': 6,
      'status': 'arrived',
      'allowed_actions': ['start', 'breakdown'],
      'no_show_available_at': '2026-01-01T10:05:00Z',
    };
    await update(t, shift(current: arrived));
    expect(find.textContaining('До сообщения о неявке'), findsOneWidget);
    expect(find.text('Неявка № 102'), findsNothing);
    const pickup = '/driver/assignments/502/start';
    api.replies[pickup] = (_) {
      api.state = shift(
        current: {
          ...arrived,
          'version': 7,
          'status': 'in_trip',
          'allowed_actions': ['complete', 'breakdown'],
        },
      );
      return {};
    };
    await tapText(t, 'Начать поездку № 102');
    expect(
      find.textContaining('Сверьте с пассажиром адрес назначения'),
      findsOneWidget,
    );
    await tapText(t, 'Адрес верен, начать № 102');
    expect(api.to(pickup).single.body, {'destination_confirmed': true});
    expect(find.text('Завершить поездку № 102'), findsOneWidget);
    await end(t);
  });

  testWidgets(
    'М31–М32 · сообщение о неявке и поломке, решение остаётся у диспетчера',
    (t) async {
      final arrived = job(
        status: 'arrived',
        actions: ['start', 'no_show', 'breakdown'],
      );
      await start(t, shift(current: arrived));
      const noShow = '/driver/assignments/501/no-show';
      api.replies[noShow] = (_) {
        api.state = shift(
          current: job(
            status: 'arrived',
            actions: ['breakdown'],
            review: 'no_show_check',
          ),
        );
        return {'result': 'review_requested'};
      };
      await tapText(t, 'Неявка № 101');
      await tapText(t, 'Подтвердить неявку № 101');
      expect(api.to(noShow).single.body, isNull);
      expect(find.text('Начать поездку № 101'), findsNothing);
      const breakdown = '/driver/assignments/501/breakdown';
      api.replies[breakdown] = (_) {
        api.state = shift(
          current: job(actions: [], review: 'breakdown'),
          accepting: false,
        );
        return {'result': 'review_requested'};
      };
      await tapText(t, 'Поломка · заказ № 101');
      expect(find.textContaining('Машина А001АА62'), findsOneWidget);
      await t.enterText(find.byType(TextField), 'Прокол');
      await tapText(t, 'Сообщить о поломке № 101');
      expect(api.to(breakdown).single.body, {'comment': 'Прокол'});
      expect(
        find.textContaining('проверяет сообщение о поломке'),
        findsOneWidget,
      );
      expect(find.textContaining('Завершить поездку'), findsNothing);
      await end(t);
    },
  );
}
