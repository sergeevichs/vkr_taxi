import 'dart:async';

import 'package:flutter_test/flutter_test.dart';
import 'package:kasimov_taxi/api.dart';
import 'package:kasimov_taxi/main.dart';
import 'package:material_ui/material_ui.dart';

import 'support.dart';

void main() {
  testWidgets(
    'М01, М02, М04 · ввод имени не требует нового кода, отдельный выход',
    (tester) async {
      final api = Stand();
      final vault = MemoryVault();
      api.replies['/auth/otp/verify'] = (c) {
        if (c.body!['name'] == null) {
          throw const Problem('name_required', 'Нужно имя', status: 422);
        }
        return {'account': api.me, 'tokens': oldTokens};
      };
      await tester.pumpWidget(TaxiApp(api: api, vault: vault));
      await tester.pumpAndSettle();
      expect(find.textContaining('Тестовый режим'), findsOneWidget);
      await tester.enterText(find.byType(TextField), api.me['phone']);
      await tapText(tester, 'Получить код');
      expect(find.textContaining('Запрос № 18'), findsOneWidget);
      expect(
        tester
            .widget<TextButton>(
              find.widgetWithText(TextButton, 'Повтор через 60 с'),
            )
            .onPressed,
        isNull,
      );
      await tester.enterText(find.byType(TextField), '123456');
      await tapText(tester, 'Войти');
      await tester.enterText(find.byType(TextField).last, 'Семён');
      await tapText(tester, 'Войти');
      expect(api.to('/auth/otp/request'), hasLength(1));
      expect(api.to('/auth/otp/verify').last.body, {
        'challenge_id': 18,
        'code': '123456',
        'name': 'Семён',
      });
      expect(find.text('Пассажир'), findsOneWidget);
      await tapText(tester, 'Профиль');
      expect(find.text('Участник 1'), findsOneWidget);
      await tapText(tester, 'Выйти на этом устройстве');
      await tapText(tester, 'Выйти');
      expect(find.text('Получить код'), findsOneWidget);
      expect(find.text('Участник 1'), findsNothing);
      expect(api.to('/auth/logout').single.method, 'POST');
      expect(api.to('/me/deactivate'), isEmpty);
      expect(vault.entries, isEmpty);
      await tester.pumpWidget(const SizedBox());
    },
  );

  testWidgets('М01 · отправка один раз, срок повтора, смена номера', (
    tester,
  ) async {
    final api = Stand();
    final delayed = Completer<Json>();
    api.replies['/auth/otp/request'] = (_) => delayed.future;
    await tester.pumpWidget(TaxiApp(api: api, vault: MemoryVault()));
    await tester.pumpAndSettle();
    await tester.tap(find.text('Получить код'));
    await tester.tap(find.text('Получить код'));
    expect(api.to('/auth/otp/request'), hasLength(1));
    delayed.complete({
      'challenge_id': 18,
      'expires_at': '2026-01-01T10:00:00Z',
      'resend_at': serverTime,
      'server_time': serverTime,
    });
    await tester.pumpAndSettle();
    expect(find.text('Срок кода истёк'), findsOneWidget);
    expect(find.text('Запросить ещё раз'), findsOneWidget);
    await tapText(tester, 'Изменить номер');
    expect(find.text('Получить код'), findsOneWidget);
    await tester.pumpWidget(const SizedBox());
  });

  testWidgets(
    'М05, М06 · режим хранится, при смене указано препятствие, после закрытия подтверждение',
    (tester) async {
      final api = Stand(user: account(approved: true));
      final vault = MemoryVault();
      await enter(api, vault);
      api.state = {...closedShift(), 'shift_state': 'open', 'shift_no': 5};
      await tester.pumpWidget(TaxiApp(api: api, vault: vault));
      await tester.pumpAndSettle();
      await tapText(tester, 'Профиль');
      expect(find.textContaining('завершите смену'), findsOneWidget);
      expect(
        tester
            .widget<TextButton>(
              find.widgetWithText(TextButton, 'Отключить учётную запись'),
            )
            .onPressed,
        isNull,
      );
      await tapText(tester, 'Стать водителем');
      expect(find.text('Водитель'), findsOneWidget);
      await tester.pumpWidget(const SizedBox());
      final next = Stand(user: api.me);
      await tester.pumpWidget(TaxiApp(api: next, vault: vault));
      await tester.pumpAndSettle();
      expect(find.text('Водитель'), findsOneWidget);
      await tapText(tester, 'Профиль');
      await tapText(tester, 'Отключить учётную запись');
      await tapText(tester, 'Назад');
      expect(next.to('/me/deactivate'), isEmpty);
      await tapText(tester, 'Отключить учётную запись');
      await tapText(tester, 'Отключить запись');
      expect(next.to('/me/deactivate').single.key, isNotNull);
      expect(next.to('/auth/logout'), isEmpty);
      expect(find.text('Получить код'), findsOneWidget);
      await tester.pumpWidget(const SizedBox());
    },
  );

  testWidgets(
    'T11-03 · сворачивание останавливает опрос, возврат обновляет без ожидания таймера',
    (tester) async {
      final api = Stand(user: account(approved: true));
      final vault = MemoryVault();
      await enter(api, vault);
      await tester.pumpWidget(TaxiApp(api: api, vault: vault));
      await tester.pumpAndSettle();
      final before = api.to('/driver/state').length;
      tester.binding.handleAppLifecycleStateChanged(AppLifecycleState.inactive);
      tester.binding.handleAppLifecycleStateChanged(AppLifecycleState.hidden);
      tester.binding.handleAppLifecycleStateChanged(AppLifecycleState.paused);
      await tester.pump(const Duration(seconds: 11));
      expect(api.to('/driver/state'), hasLength(before));
      tester.binding.handleAppLifecycleStateChanged(AppLifecycleState.hidden);
      tester.binding.handleAppLifecycleStateChanged(AppLifecycleState.inactive);
      tester.binding.handleAppLifecycleStateChanged(AppLifecycleState.resumed);
      await tester.pump();
      expect(api.to('/driver/state'), hasLength(before + 1));
      await tester.pumpWidget(const SizedBox());
    },
  );
}
