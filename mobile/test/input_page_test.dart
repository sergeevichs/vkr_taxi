import 'dart:convert';
import 'dart:io';

import 'package:flutter_test/flutter_test.dart';
import 'package:kasimov_taxi/api.dart';
import 'package:kasimov_taxi/input_page.dart';
import 'package:kasimov_taxi/input_protocol.dart';
import 'package:kasimov_taxi/profile.dart';
import 'package:kasimov_taxi/rides.dart';
import 'package:kasimov_taxi/theme.dart';
import 'package:material_ui/material_ui.dart';

import 'capture.dart';
import 'input_device.dart';
import 'support.dart';

const revision = '0123456789abcdef0123456789abcdef01234567';

void main() {
  TestWidgetsFlutterBinding.ensureInitialized();
  setUpAll(loadFonts);
  final catalog = jsonDecode(
    File('../data/addresses.geojson').readAsStringSync(),
  );
  final places = {
    for (final item in catalog['features'])
      item['id']: {
        'id': item['id'],
        'display_address': item['properties']['display_address'],
        'point': item['geometry'],
      },
  };
  late Stand api;
  late Rides rides;
  late MemoryVault vault;
  late FakeVoice voice;
  late bool offline;
  late String version;
  final field = find.byKey(const ValueKey('Откуда'));
  final mic = find.byTooltip('Продиктовать «Откуда»');
  List<Json> rows([String mode = 'study']) =>
      (jsonDecode(vault.entries['v06.1.$mode']!)['rows'] as List).cast<Json>();

  Future<void> start(
    WidgetTester t, {
    bool training = false,
    bool profile = false,
    double scale = 1,
  }) async {
    vault = MemoryVault();
    voice = FakeVoice();
    offline = false;
    version = catalogVersion;
    api = Stand()..webSocket = true;
    api.replies['/places'] = (call) => {
      'catalog_version': version,
      'items': [
        for (final item in places.values)
          if (item['display_address'] == call.query!['q'] ||
              (call.query!['q'] == 'Ленина' &&
                  item['id'].startsWith('lenina-3')))
            item,
      ],
    };
    rides = Rides(await enter(api, vault));
    await rides.start();
    await t.pumpWidget(
      MaterialApp(
        theme: taxiTheme(),
        debugShowCheckedModeBanner: false,
        builder: (context, child) => MediaQuery(
          data: MediaQuery.of(context)
              .copyWith(textScaler: TextScaler.linear(scale)),
          child: RepaintBoundary(key: screenKey, child: child),
        ),
        home: profile
            ? Scaffold(body: Profile(rides, onSwitch: () {}))
            : InputPage(
                rides,
                training: training,
                revision: revision,
                voice: voice,
                tiles: () => FakeTiles(offline),
              ),
      ),
    );
    await t.pumpAndSettle();
  }

  Future<void> end(WidgetTester t) async {
    await t.pumpWidget(const SizedBox());
    rides.dispose();
    api.close();
  }

  Future<void> open(WidgetTester t) async {
    await tapText(t, 'Открыть задание');
    expect(t.widget<TextField>(field).controller!.text, isEmpty);
    expect(find.text('Куда'), findsNothing);
    expect(find.text('Рассчитать поездку'), findsNothing);
  }

  Future<void> results(WidgetTester t) async {
    await t.pump(const Duration(milliseconds: 330));
    await t.pumpAndSettle();
  }

  testWidgets('Профиль. Доступ к опытам только в исследовательской сборке', (
    t,
  ) async {
    await start(t, profile: true);
    if (validRevision(const String.fromEnvironment('STUDY_REVISION'))) {
      await tapText(t, 'Тренировка');
      expect(find.text('Задание 1 · Голос'), findsOneWidget);
      await t.pageBack();
      await t.pumpAndSettle();
      await tapText(t, 'Основная серия');
      expect(find.text('улица Ленина, 3'), findsOneWidget);
    } else {
      expect(find.text('Исследование ввода'), findsNothing);
    }
    await end(t);
  });

  testWidgets('V06. Тренировка на двух других адресах. Сброс между заданиями', (
    t,
  ) async {
    sizeScreen(t, 360, 760);
    await start(t, training: true);
    await capture(t, 'training');
    await open(t);
    expect(vault.entries.containsKey('v06.1.training'), isFalse);
    await t.tap(field);
    await t.pump();
    expect(vault.entries.containsKey('v06.1.training'), isFalse);
    final down = await t.startGesture(t.getCenter(mic));
    await t.pump();
    expect(rows('training').single['outcome'], 'started');
    await down.up();
    await t.pumpAndSettle();
    const first = 'Касимов, Октябрьская улица, 8';
    voice.results.single(first);
    voice.endings.single(null);
    await results(t);
    await capture(t, 'search');
    await t.ensureVisible(find.widgetWithText(OutlinedButton, first));
    await t.tap(find.widgetWithText(OutlinedButton, first));
    await t.pumpAndSettle();
    await tapText(t, 'Подтвердить подачу');
    expect(rows('training').single['outcome'], 'correct');
    expect(find.textContaining('мышью на экранной клавиатуре'), findsOneWidget);
    await open(t);
    await t.tap(mic);
    await t.pumpAndSettle();
    expect(voice.results.length, 1);
    expect(rows('training').length, 1);
    const second = 'Касимов, Советская улица, 17';
    await t.tap(field);
    await t.pump();
    expect(rows('training').last['outcome'], 'started');
    voice.results.single('поздняя диктовка');
    await t.enterText(field, second);
    await results(t);
    await t.ensureVisible(find.widgetWithText(OutlinedButton, second));
    await t.tap(find.widgetWithText(OutlinedButton, second));
    await t.pumpAndSettle();
    await tapText(t, 'Подтвердить подачу');
    expect(find.text('Сохранено 2 из 2'), findsOneWidget);
    expect(find.text('Открыть задание'), findsNothing);
    expect(rows('training').map((r) => r['outcome']), ['correct', 'correct']);
    expect(rows('training').map((r) => r['selected_place_id']), [
      'oktyabrskaya-8',
      'sovetskaya-17',
    ]);
    expect(vault.entries.containsKey('v06.1.study'), isFalse);
    expect(api.to('/orders'), isEmpty);
    expect(api.to('/quotes'), isEmpty);
    expect(api.to('/places'), hasLength(2));
    await end(t);
  });

  testWidgets(
    'Диктовка, три нажатия и смена выбранного дома. Ошибочное подтверждение',
    (t) async {
      await start(t);
      await open(t);
      await t.tap(mic);
      await t.pumpAndSettle();
      voice.results.single('Лен');
      voice.endings.single(null);
      await t.pump();
      await t.tap(mic);
      await t.pumpAndSettle();
      voice.results.last('Лен');
      voice.endings.last(null);
      for (final text in ['Лени', 'Ленин', 'Ленина']) {
        await t.enterText(field, text);
        await t.pump();
      }
      await results(t);
      await tapText(t, 'Касимов, улица Ленина, 3');
      await tapText(t, 'К списку адресов');
      await tapText(t, 'Касимов, улица Ленина, 3А');
      await tapText(t, 'Подтвердить подачу');
      final row = rows().single;
      expect(row['initial_method'], 'voice');
      expect(row['confirmed'], true);
      expect(row['outcome'], 'incorrect');
      for (final key in corrections) {
        expect(row[key], 1);
      }
      expect(row['selected_place_id'], 'lenina-3a');
      expect(find.text('Задание 2 · Клавиатура'), findsOneWidget);
      expect(find.text('lenina-3'), findsNothing);
      await end(t);
    },
  );

  testWidgets(
    'Отказ микрофона, ручной ввод, отказ карты и прерывание после выбора',
    (t) async {
      await start(t);
      offline = true;
      await open(t);
      await t.tap(mic);
      await t.pumpAndSettle();
      voice.endings.single(const Problem('microphone', 'Микрофон недоступен'));
      await t.pump();
      await t.enterText(field, 'Ленина');
      await results(t);
      await tapText(t, 'Касимов, улица Ленина, 3');
      expect(find.text('Загрузить карту ещё раз'), findsOneWidget);
      await tapText(t, 'Прервать');
      final row = rows().single;
      expect(row['outcome'], 'interrupted');
      expect(row['initial_method'], 'voice');
      expect(row['confirmed'], false);
      expect(row['selected_place_id'], 'lenina-3');
      expect(row['note'], contains('speech_error'));
      expect(row['note'], contains('map_error'));
      expect(row['duration_ms'], isNonNegative);
      await end(t);
    },
  );

  testWidgets(
    'Сворачивание завершает ровно одну попытку, запоздалый результат отброшен',
    (t) async {
      await start(t);
      await open(t);
      await t.tap(mic);
      await t.pumpAndSettle();
      t.binding.handleAppLifecycleStateChanged(AppLifecycleState.inactive);
      t.binding.handleAppLifecycleStateChanged(AppLifecycleState.hidden);
      t.binding.handleAppLifecycleStateChanged(AppLifecycleState.paused);
      await t.pumpAndSettle();
      t.binding.handleAppLifecycleStateChanged(AppLifecycleState.hidden);
      t.binding.handleAppLifecycleStateChanged(AppLifecycleState.inactive);
      t.binding.handleAppLifecycleStateChanged(AppLifecycleState.resumed);
      voice.results.single('Ленина');
      await results(t);
      expect(rows().single['note'], 'background');
      expect(rows().single['outcome'], 'interrupted');
      expect(api.to('/places'), isEmpty);
      await end(t);
    },
  );

  testWidgets(
    'Смена справочника не позволяет подтвердить место другой версии',
    (t) async {
      await start(t);
      version = 'other';
      await open(t);
      await t.tap(mic);
      await t.pumpAndSettle();
      voice.results.single('Ленина');
      await results(t);
      expect(rows().single['note'], 'catalog_changed');
      expect(rows().single['confirmed'], false);
      expect(find.text('Касимов, улица Ленина, 3'), findsNothing);
      await end(t);
    },
  );

  testWidgets('Ошибка записи начала не позволяет затереть номер', (t) async {
    await start(t);
    await open(t);
    vault.fail = true;
    await t.tap(mic);
    await t.pumpAndSettle();
    expect(find.text('Открыть задание'), findsNothing);
    vault.fail = false;
    await tapText(t, 'Повторить сохранение');
    expect(rows().single['note'], 'storage_error');
    expect(rows().single['outcome'], 'interrupted');
    expect(find.text('Задание 2 · Клавиатура'), findsOneWidget);
    await end(t);
  });

  testWidgets(
    'До касания можно вернуться, после касания возврат завершает попытку',
    (t) async {
      await start(t);
      await open(t);
      await tapText(t, 'Назад');
      expect(vault.entries.containsKey('v06.1.study'), isFalse);
      await open(t);
      await t.tap(mic);
      await t.pumpAndSettle();
      await t.binding.handlePopRoute();
      await t.pumpAndSettle();
      expect(rows().single['note'], 'back');
      expect(rows().single['outcome'], 'interrupted');
      await end(t);
    },
  );

  for (final width in [320.0, 360.0, 412.0]) {
    testWidgets('S12. Крупный текст, клавиатура и возврат, ширина $width', (
      t,
    ) async {
      sizeScreen(t, width, 740);
      await start(t, training: true, scale: 2);
      await open(t);
      await t.tap(mic);
      await t.pumpAndSettle();
      t.view.viewInsets = const FakeViewPadding(bottom: 290);
      await t.enterText(field, 'Ленина');
      await results(t);
      expect(find.text('Касимов, улица Ленина, 3А'), findsOneWidget);
      await t.ensureVisible(find.text('Касимов, улица Ленина, 3А'));
      await t.pumpAndSettle();
      await tapText(t, 'Прервать');
      expect(rows('training').single['outcome'], 'interrupted');
      expect(t.takeException(), isNull);
      await end(t);
    });
  }
}
