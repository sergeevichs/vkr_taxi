import 'dart:async';

import 'package:flutter_test/flutter_test.dart';
import 'package:kasimov_taxi/api.dart';
import 'package:kasimov_taxi/booking.dart';
import 'package:kasimov_taxi/home.dart';
import 'package:kasimov_taxi/rides.dart';
import 'package:kasimov_taxi/taxi_map.dart';
import 'package:kasimov_taxi/theme.dart';
import 'package:material_ui/material_ui.dart';

import 'capture.dart';
import 'input_device.dart';
import 'support.dart';

const museum = 'Касимов, Соборная площадь, 13Б';
const other = 'Касимов, Соборная площадь, 7/8';
const station = 'Касимов, Советская улица, 134';
const a = {
  'id': 'sobornaya-13b',
  'display_address': museum,
  'point': {
    'type': 'Point',
    'coordinates': [41.3891433, 54.9370969],
  },
};
const b = {
  'id': 'sovetskaya-134',
  'display_address': station,
  'point': {
    'type': 'Point',
    'coordinates': [41.4095532, 54.9470105],
  },
};
const c = {
  'id': 'sobornaya-7-8',
  'display_address': other,
  'point': {
    'type': 'Point',
    'coordinates': [41.3909675, 54.9354678],
  },
};

Json fare({
  int price = 154,
  String available = 'available',
  String? end,
  Json? to,
}) => {
  'quote_id': 81,
  'pickup': a,
  'dropoff': to ?? b,
  'price_rub': price,
  'distance_m': 2710,
  'duration_s': 360,
  'server_time': serverTime,
  'expires_at': end ?? '2026-01-01T10:02:00Z',
  'availability': available,
  'pickup_eta_s': available == 'available' ? 0 : null,
};

Future<void> type(WidgetTester t, String field, String text) async {
  final target = find.byKey(ValueKey(field));
  await t.ensureVisible(target);
  await t.enterText(target, text);
  expect(t.widget<TextField>(target).controller!.text, text);
  await t.pump(const Duration(milliseconds: 330));
  await t.pump();
}

Future<void> select(
  WidgetTester t,
  String label,
  String query,
  String address,
) async {
  await type(t, label, query);
  final option = find.widgetWithText(OutlinedButton, address);
  await t.ensureVisible(option);
  await t.pumpAndSettle();
  await t.tap(option);
  await t.pumpAndSettle();
  expect(find.text('© Участники OpenStreetMap'), findsOneWidget);
  await tapText(
    t,
    label == 'Откуда' ? 'Подтвердить подачу' : 'Подтвердить назначение',
  );
}

Future<void> pair(WidgetTester t) async {
  await select(t, 'Откуда', 'музей', museum);
  await select(t, 'Куда', 'автовокзал', station);
}

void main() {
  TestWidgetsFlutterBinding.ensureInitialized();
  setUpAll(loadFonts);
  late Rides rides;
  late Stand api;
  late FakeVoice voice;
  late bool offline;
  late String catalog;
  Future<void> start(
    WidgetTester tester, {
    bool home = false,
    double scale = 1,
  }) async {
    offline = false;
    catalog = 'catalog-1';
    api = Stand()..webSocket = true;
    voice = FakeVoice();
    api.replies['/places'] = (call) => {
      'catalog_version': catalog,
      'items': call.query?['q'] == 'музей' ? [a, c] : [b],
    };
    api.replies['/quotes'] = (_) => fare();
    rides = Rides(await enter(api, MemoryVault()));
    await rides.start();
    await tester.pumpWidget(
      MaterialApp(
        theme: taxiTheme(),
        debugShowCheckedModeBanner: false,
        builder: (context, child) => MediaQuery(
          data: MediaQuery.of(context)
              .copyWith(textScaler: TextScaler.linear(scale)),
          child: RepaintBoundary(key: screenKey, child: child),
        ),
        home: home
            ? Home(rides)
            : Scaffold(
                body: ListenableBuilder(
                  listenable: rides,
                  builder: (_, child) => Booking(
                    rides,
                    tiles: () => FakeTiles(offline),
                    voice: voice,
                  ),
                ),
              ),
      ),
    );
    await tester.pumpAndSettle();
  }

  Future<void> end(WidgetTester tester) async {
    await tester.pumpWidget(const SizedBox());
    rides.dispose();
    api.close();
  }

  testWidgets('S12 · одна пустая плитка блокирует подтверждение до повтора', (
    t,
  ) async {
    var blank = true;
    await t.pumpWidget(
      MaterialApp(
        home: Scaffold(
          body: TaxiMap(
            pickup: a,
            tiles: () => FakeTiles(false, firstBlank: blank),
            confirmation: (ready) => Text(ready ? 'Готово' : 'Ждём карту'),
          ),
        ),
      ),
    );
    await t.pumpAndSettle();
    expect(find.text('Готово'), findsNothing);
    expect(find.text('Ждём карту'), findsOneWidget);
    blank = false;
    await tapText(t, 'Загрузить карту ещё раз');
    expect(find.text('Готово'), findsOneWidget);
    expect(find.text('Загрузить карту ещё раз'), findsNothing);
  });

  testWidgets('S12 · карта маршрута загружает только видимый масштаб', (
    t,
  ) async {
    final tiles = FakeTiles(false);
    await t.pumpWidget(
      MaterialApp(
        home: Scaffold(
          body: TaxiMap(
            pickup: a,
            dropoff: b,
            tiles: () => tiles,
            geometry: const {
              'coordinates': [
                [41.3891433, 54.9370969],
                [41.39472, 54.939058],
                [41.4095532, 54.9470105],
              ],
            },
          ),
        ),
      ),
    );
    await t.pumpAndSettle();
    expect(tiles.zooms, hasLength(1));
    expect(tiles.zooms.single, lessThan(17));
    await t.pump(networkTimeout);
    expect(find.text('Загрузить карту ещё раз'), findsNothing);
    expect(find.byType(LinearProgressIndicator), findsNothing);
  });

  for (final width in [320, 360, 412]) {
    for (final scale in [1.0, 2.0]) {
      for (final keyboard in [false, true]) {
        testWidgets('T11-01 · $width × $scale, клавиатура $keyboard', (
          t,
        ) async {
          sizeScreen(
            t,
            width.toDouble(),
            width == 320 ? 700 : 840,
            keyboard: keyboard ? 246 : 0,
          );
          await start(t, home: true, scale: scale);
          await type(t, 'Откуда', 'музей');
          await t.pumpAndSettle();
          expect(find.byTooltip('Продиктовать «Откуда»'), findsOneWidget);
          expect(find.byTooltip('Продиктовать «Куда»'), findsOneWidget);
          expect(find.text('Подтвердить подачу'), findsNothing);
          expect(api.to('/places').single.query, {'q': 'музей'});
          for (final address in [museum, other]) {
            final item = find.text(address);
            await t.ensureVisible(item);
            await t.pumpAndSettle();
            expect(item.hitTestable(), findsOneWidget);
            expect(t.widget<Text>(item).maxLines, isNull);
          }
          if (!keyboard &&
              ((width == 320 && scale == 2) || (width == 412 && scale == 1))) {
            await t.ensureVisible(find.widgetWithText(OutlinedButton, museum));
            await t.pumpAndSettle();
            await capture(t, 'search-$width');
          }
          expect(t.takeException(), isNull);
          await end(t);
        });
      }
    }
  }

  testWidgets('T11-01 · поворот с сохранением фокуса и доступными подписями', (
    t,
  ) async {
    sizeScreen(t, 360, 740);
    await start(t, home: true);
    await type(t, 'Куда', 'музей');
    t.view.physicalSize = const Size(740, 360);
    await t.pumpAndSettle();
    final input = t.widget<TextField>(find.byKey(const ValueKey('Куда')));
    expect(input.focusNode!.hasFocus, isTrue);
    expect(input.controller!.text, 'музей');
    expect(find.bySemanticsLabel(RegExp('Куда')), findsWidgets);
    expect(find.text(other), findsOneWidget);
    expect(t.takeException(), isNull);
    await end(t);
  });

  testWidgets(
    'T11-03 · отказ в микрофоне, отсутствие языка и отзыв разрешения',
    (t) async {
      await start(t);
      expect(voice.results, isEmpty);
      for (final code in [
        'Микрофон недоступен',
        'Нет русского языка',
        'Разрешение отозвано',
      ]) {
        await t.tap(find.byTooltip('Продиктовать «Откуда»'));
        await t.pump();
        if (code == 'Разрешение отозвано') {
          voice.results.last('частичный текст');
        }
        voice.endings.last(Problem('audio', code));
        await t.pump();
        expect(find.text(code), findsOneWidget);
        await type(t, 'Откуда', 'музей');
        expect(find.text(museum), findsOneWidget);
      }
      await end(t);
    },
  );

  testWidgets(
    'T08-02 · старая речь, ручная правка, смена поля, остановка, уход',
    (t) async {
      await start(t);
      await t.tap(find.byTooltip('Продиктовать «Откуда»'));
      await t.pump();
      expect(find.text('Слушаю · Откуда'), findsOneWidget);
      voice.results.first('Соборная площадь 13');
      await type(t, 'Откуда', 'Соборная площадь 13Б');
      voice.results.first('Соборная площадь 13');
      expect(
        t
            .widget<TextField>(find.byKey(const ValueKey('Откуда')))
            .controller!
            .text,
        'Соборная площадь 13Б',
      );
      await t.tap(find.byTooltip('Продиктовать «Откуда»'));
      await t.pump();
      await t.tap(find.byTooltip('Продиктовать «Куда»'));
      await t.pump();
      voice.results[1]('неверный адрес');
      expect(find.text('неверный адрес'), findsNothing);
      voice.results.last('автовокзал');
      await t.pump(const Duration(milliseconds: 310));
      expect(find.text(station), findsOneWidget);
      await t.tap(find.byTooltip('Остановить диктовку «Куда»'));
      await t.pump();
      expect(voice.cancelled, 3);
      await end(t);
      voice.results.last('после ухода');
      expect(t.takeException(), isNull);
    },
  );

  testWidgets('T08-02 · более поздний ответ по прежней строке отбрасывается', (
    t,
  ) async {
    await start(t);
    final slow = Completer<Json>();
    api.replies['/places'] = (call) => call.query!['q'] == 'первый'
        ? slow.future
        : {
            'catalog_version': catalog,
            'items': [a],
          };
    await type(t, 'Откуда', 'первый');
    await type(t, 'Откуда', 'второй');
    slow.complete({
      'catalog_version': catalog,
      'items': [b],
    });
    await t.pumpAndSettle();
    expect(find.text(museum), findsOneWidget);
    expect(find.text(station), findsNothing);
    await end(t);
  });

  testWidgets(
    'T11-03 · при сбое карты точку нельзя подтвердить до успешного повтора',
    (t) async {
      await start(t);
      offline = true;
      await type(t, 'Откуда', 'музей');
      await tapText(t, museum);
      final confirm = find.widgetWithText(FilledButton, 'Подтвердить подачу');
      expect(t.widget<FilledButton>(confirm).onPressed, isNull);
      offline = false;
      await tapText(t, 'Загрузить карту ещё раз');
      expect(t.widget<FilledButton>(confirm).onPressed, isNotNull);
      await tapText(t, 'Подтвердить подачу');
      expect(api.to('/quotes'), isEmpty);
      await end(t);
    },
  );

  testWidgets('T08-02 · поздний расчёт А–Б после А–В и повторного А–Б', (
    t,
  ) async {
    await start(t);
    await pair(t);
    final slow = Completer<Json>();
    api.replies['/quotes'] = (_) => slow.future;
    await tapText(t, 'Рассчитать поездку');
    expect(api.to('/quotes').single.body, {
      'pickup_id': 'sobornaya-13b',
      'dropoff_id': 'sovetskaya-134',
      'catalog_version': 'catalog-1',
    });
    api.replies['/quotes'] = (_) => fare(price: 181, to: c);
    await select(t, 'Куда', 'музей', other);
    await tapText(t, 'Рассчитать поездку');
    expect(find.text('Заказать за 181 ₽'), findsOneWidget);
    api.replies['/quotes'] = (_) => fare(price: 175);
    await select(t, 'Куда', 'автовокзал', station);
    expect(find.text('Заказать за 181 ₽'), findsNothing);
    await tapText(t, 'Рассчитать поездку');
    slow.complete(fare(price: 96));
    await t.pumpAndSettle();
    expect(find.text('Заказать за 175 ₽'), findsOneWidget);
    expect(find.text('Заказать за 96 ₽'), findsNothing);
    await end(t);
  });

  testWidgets('T08-04 · совпадение ID, смешение каталогов и отказ М08', (
    t,
  ) async {
    await start(t);
    await select(t, 'Откуда', 'музей', museum);
    await select(t, 'Куда', 'музей', museum);
    expect(find.textContaining('Выберите разные точки'), findsOneWidget);
    catalog = 'catalog-2';
    await select(t, 'Куда', 'автовокзал', station);
    expect(find.textContaining('Выберите «Откуда» повторно'), findsOneWidget);
    expect(
      t
          .widget<FilledButton>(
            find.widgetWithText(FilledButton, 'Рассчитать поездку'),
          )
          .onPressed,
      isNull,
    );
    await select(t, 'Откуда', 'музей', museum);
    api.replies['/quotes'] = (_) => throw const Problem(
      'catalog_changed',
      'Выберите адреса заново',
      status: 409,
    );
    await tapText(t, 'Рассчитать поездку');
    expect(find.text('Выберите адреса заново'), findsOneWidget);
    expect(
      t
          .widget<FilledButton>(
            find.widgetWithText(FilledButton, 'Повторить расчёт'),
          )
          .onPressed,
      isNull,
    );
    await end(t);
  });

  for (final state in ['no_driver', 'routing_unavailable', 'expired']) {
    testWidgets('М08 · $state, новый расчёт требует явного согласия', (
      t,
    ) async {
      await start(t);
      await pair(t);
      api.replies['/quotes'] = (_) =>
          state == 'expired' ? fare(end: serverTime) : fare(available: state);
      await tapText(t, 'Рассчитать поездку');
      expect(find.text('154 ₽ · наличные'), findsOneWidget);
      expect(find.text('Заказать за 154 ₽'), findsNothing);
      if (state == 'routing_unavailable') {
        expect(find.text('Время подачи пока недоступно'), findsOneWidget);
      }
      api.replies['/quotes'] = (_) => fare(price: 199);
      await tapText(
        t,
        state == 'expired' ? 'Обновить расчёт' : 'Проверить ещё раз',
      );
      expect(api.to('/orders'), isEmpty);
      expect(find.text('Заказать за 199 ₽'), findsOneWidget);
      expect(find.textContaining('Подача ≈ 0 мин'), findsOneWidget);
      await end(t);
    });
  }

  testWidgets(
    'T11-02 · М09 с потерянным ответом нельзя сменить на новую заявку',
    (t) async {
      await start(t);
      await pair(t);
      await tapText(t, 'Рассчитать поездку');
      api.replies['/orders'] = (_) => throw Problem.offline;
      await tapText(t, 'Заказать за 154 ₽');
      expect(find.text('Проверяем, создан ли заказ'), findsOneWidget);
      expect(find.textContaining('Заказать за'), findsNothing);
      final original = api.to('/orders').single;
      expect(original.body, {'quote_id': 81});
      expect(original.key, isNotNull);
      api.replies['/orders'] = (_) => {'order_id': 102};
      api.active = order(id: 102, version: 3, status: 'waiting');
      await tapText(t, 'Повторить');
      expect(api.to('/orders').last.key, original.key);
      expect(rides.order?['version'], 3);
      await end(t);
    },
  );
}
