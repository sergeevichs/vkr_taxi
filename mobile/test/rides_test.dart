import 'dart:async';

import 'package:flutter_test/flutter_test.dart';
import 'package:kasimov_taxi/api.dart';
import 'package:kasimov_taxi/rides.dart';

import 'support.dart';

Future<Rides> client(Stand api) async {
  late Rides rides;
  final session = await enter(api, MemoryVault(), onEnd: (_) => rides.reset());
  rides = Rides(session);
  addTearDown(rides.dispose);
  return rides;
}

void main() {
  test('T09-05 · 7 → 9 → 9 → 8 и новая ETA той же версии', () async {
    Json route(
      int version,
      int at, {
      int assignment = 81,
      String kind = 'current',
    }) => order(
      version: version,
      status: 'en_route',
      time: '2026-01-01T10:01:0${at}Z',
      assignment: {
        'assignment_id': assignment,
        'kind': kind,
        'pickup_eta_s': 200 - at,
        'eta_updated_at': '2026-01-01T10:00:0${at}Z',
      },
    );
    final api = Stand()..active = route(7, 1);
    final rides = await client(api);
    await rides.start();
    expect(rides.order?['version'], 7);
    final delayed = Completer<Json>();
    api.replies['/orders/101'] = (_) => delayed.future;
    void signal(int v) =>
        rides.signal({'order_id': 101, 'version': v, 'type': 'order.changed'});
    signal(9);
    signal(9);
    signal(8);
    expect(api.to('/orders/101'), hasLength(1));
    api.replies.remove('/orders/101');
    api.active = route(9, 3);
    delayed.complete(route(7, 2));
    await Future<void>.delayed(Duration.zero);
    expect(api.to('/orders/101'), hasLength(2));
    expect(rides.order?['version'], 9);
    signal(9);
    signal(8);
    expect(api.to('/orders/101'), hasLength(2));
    for (final stale in [
      route(8, 4),
      route(9, 2),
      route(9, 5, assignment: 97),
      route(9, 5, kind: 'next'),
    ]) {
      api.active = stale;
      await rides.sync();
      expect(rides.order?['assignment']['pickup_eta_s'], 197);
    }
    api.active = route(9, 6);
    await rides.sync();
    expect(rides.order?['assignment']['pickup_eta_s'], 194);
  });

  test(
    'T09-05 · поздний пустой М10 не перекрывает уже известный номер',
    () async {
      final api = Stand()..active = order(id: 302);
      final old = Completer<Json>();
      api.replies['/orders/active'] = (_) => old.future;
      final rides = await client(api);
      final initial = rides.start();
      final pending = rides.follow(302);
      old.complete({'order': null});
      await Future.wait([initial, pending]);
      expect(rides.order?['order_id'], 302);
      expect(api.to('/orders/302'), hasLength(1));
    },
  );

  test('М04 · ни пустой, ни непустой ответ после выхода не восстанавливает карточку', () async {
    final api = Stand();
    final delayed = Completer<Json>();
    api.replies['/orders/active'] = (_) => delayed.future;
    final rides = await client(api);
    final old = rides.start();
    await rides.session.clear();
    api.me = account(id: 2);
    api.replies.remove('/orders/active');
    await rides.session.verify(11, 'model', null);
    await rides.start();
    delayed.complete({'order': order()});
    await old;
    expect(rides.order, isNull);
    expect(rides.session.userId, 2);
    expect(rides.passengerError, isNull);
  });

  testWidgets(
    'T09-06 · HTTP до подключения, опрос без сигнала, повторная сверка при подключении',
    (tester) async {
      final api = Stand();
      final rides = await client(api);
      await rides.start();
      expect(rides.connected, isFalse);
      expect(rides.checked, isTrue);
      expect(api.to('/orders/active'), hasLength(1));
      api.active = order();
      await tester.pump(syncInterval);
      expect(rides.hasOrder, isTrue);
      api.webSocket = true;
      await tester.pump(syncInterval);
      expect(rides.connected, isTrue);
      expect(api.to('/orders/101'), hasLength(greaterThanOrEqualTo(2)));
      api.active = order(version: 8, status: 'completed');
      api.replies['/orders/active'] = (_) => {'order': null};
      await tester.pump(syncInterval);
      expect(rides.order?['status'], 'completed');
      expect(rides.hasOrder, isFalse);
      rides.pause();
    },
  );

  testWidgets(
    'T09-06, T10-08 · при живом WS пропущено единственное предложение',
    (tester) async {
      final api = Stand(user: account(approved: true))..webSocket = true;
      api.state = {'shift_state': 'open', 'server_time': serverTime};
      final rides = await client(api);
      await rides.start();
      expect(rides.onShift, isTrue);
      api.state = {
        ...api.state,
        'offer': {
          'order_id': 91,
          'version': 8,
          'offer_id': 16,
          'expires_at': '2026-01-01T10:00:15Z',
        },
      };
      await tester.pump(syncInterval);
      expect(rides.shift?['offer']['offer_id'], 16);
      final before = api.to('/driver/state').length;
      api.state = {...api.state, 'offer': null};
      api.events.add({'type': 'sync_required'});
      await tester.pump();
      expect(api.to('/driver/state'), hasLength(before + 1));
      expect(rides.shift?['offer'], isNull);
      rides.pause();
    },
  );

  test('T11-03 · возвращение из фона отвергает старую М25, подтверждает новую смену', () async {
    final api = Stand(user: account(approved: true));
    final delayed = Completer<Json>();
    api.replies['/driver/state'] = (_) => delayed.future;
    final rides = await client(api);
    final old = rides.start();
    rides.pause();
    expect(rides.available, isFalse);
    api.replies.remove('/driver/state');
    api.state = {
      'shift_state': 'open',
      'shift_no': 2,
      'server_time': serverTime,
    };
    await rides.start();
    expect(rides.available, isTrue);
    delayed.complete(closedShift());
    await old;
    expect(rides.shift?['shift_no'], 2);
  });
}
