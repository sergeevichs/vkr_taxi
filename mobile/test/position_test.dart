import 'dart:async';

import 'package:flutter_test/flutter_test.dart';
import 'package:kasimov_taxi/api.dart';
import 'package:kasimov_taxi/position.dart';
import 'package:kasimov_taxi/rides.dart';

import 'device.dart';
import 'support.dart';

Json state({
  int shift = 1,
  int? last = 7,
  bool source = true,
  String type = 'device',
  bool closing = false,
}) => {
  'shift_state': closing ? 'closing' : 'open',
  'shift_no': shift,
  'server_time': serverTime,
  'position_source': type,
  'can_send_position': source,
  'can_claim_position': !source,
  'last_message_no': last,
  'has_contact': true,
};

void main() {
  late Device device;
  late Stand api;
  late Rides rides;
  late PositionSender sender;
  const point = '/driver/position';
  const heartbeat = '/driver/heartbeat';
  Future<void> setup(Json data) async {
    device = Device();
    api = Stand(user: account(approved: true))..state = data;
    api.replies[point] = (r) => {
      'accepted': true,
      'last_message_no': r.body!['message_no'],
    };
    api.replies[heartbeat] = (_) => {};
    rides = Rides(await enter(api, MemoryVault()));
    sender = PositionSender(rides, location: device);
    await rides.start();
    await Future<void>.value();
  }

  void finish() {
    sender.dispose();
    rides.dispose();
    api.close();
    unawaited(device.events.close());
  }

  testWidgets(
    'G03 · М25 перед М23, без нового измерения только М24, 80 м не заменяются',
    (t) async {
      await setup(state());
      expect(api.to('/driver/state'), isNotEmpty);
      device.point(1);
      await t.pump();
      expect(api.to(point).single.body, {
        'shift_no': 1,
        'message_no': 8,
        'source': 'device',
        'latitude': 54.9370969,
        'longitude': 41.3891433,
        'accuracy_m': 9.0,
        'measured_at': '2026-01-01T10:00:01.000Z',
      });
      device.point(1);
      await t.pump(syncInterval);
      expect(api.to(heartbeat).single.body, {'shift_no': 1});
      expect(api.to(point), hasLength(1));
      api.state = state(last: 8, closing: true);
      device.point(8);
      device.point(9, accuracy: 80);
      device.point(7);
      await t.pump(syncInterval);
      expect(api.to(point).last.body?['accuracy_m'], 80);
      expect(
        api.to(point).last.body?['measured_at'],
        '2026-01-01T10:00:09.000Z',
      );
      expect(api.to(point).last.body?['message_no'], 9);
      finish();
    },
  );

  testWidgets(
    'G03 · медленная передача, только новейшая ожидающая точка, смена после паузы',
    (t) async {
      await setup(state());
      final ack = Completer<Json>();
      api.replies[point] = (_) => ack.future;
      device.point(1);
      await t.pump();
      device.point(2);
      device.point(3);
      await t.pump(syncInterval);
      expect(api.to(point), hasLength(1));
      expect(api.to(heartbeat), isEmpty);
      ack.complete({'accepted': false, 'last_message_no': 18});
      await t.pump();
      expect(sender.error?.code, 'position_rejected');
      await t.pump(syncInterval);
      expect(api.to(point).last.body?['message_no'], 19);
      expect(
        api.to(point).last.body?['measured_at'],
        '2026-01-01T10:00:03.000Z',
      );
      rides.pause();
      device.point(10);
      await t.pump(const Duration(seconds: 11));
      expect(api.to(point), hasLength(2));
      api.state = state(shift: 2, last: null);
      await rides.start();
      await t.pump();
      expect(device.events.hasListener, isTrue);
      device.point(23);
      await t.pump();
      expect(api.to(point).last.body?['shift_no'], 2);
      expect(api.to(point).last.body?['message_no'], 1);
      finish();
    },
  );

  testWidgets(
    'S04 · после отклонения точки из будущего можно исправить часы без перезапуска',
    (t) async {
      await setup(state(last: null));
      final ack = Completer<Json>();
      api.replies[point] = (_) => ack.future;
      device.point(600);
      await t.pump();
      expect(api.to(point).single.body?['message_no'], 1);
      device.point(3);
      await t.pump();
      ack.complete({'accepted': false, 'last_message_no': null});
      await t.pump();
      expect(sender.error?.code, 'position_rejected');
      api.replies[point] = (_) => {'accepted': true, 'last_message_no': 2};
      device.point(4);
      await t.pump();
      expect(api.to(point), hasLength(1));
      await t.pump(syncInterval);
      expect(api.to(point), hasLength(2));
      expect(api.to(point).last.body?['message_no'], 2);
      expect(
        api.to(point).last.body?['measured_at'],
        '2026-01-01T10:00:04.000Z',
      );
      expect(sender.error, isNull);
      finish();
    },
  );

  testWidgets(
    'S04 · запоздалый замер во время отправки отбрасывается после подтверждения',
    (t) async {
      await setup(state(last: null));
      final ack = Completer<Json>();
      api.replies[point] = (_) => ack.future;
      device.point(4);
      await t.pump();
      device.point(3);
      await t.pump();
      ack.complete({'accepted': true, 'last_message_no': 1});
      await t.pump(syncInterval);
      expect(api.to(point), hasLength(1));
      expect(api.to(heartbeat), hasLength(1));
      finish();
    },
  );

  testWidgets('S04 · после паузы старое измерение не становится новой точкой', (
    t,
  ) async {
    await setup(state());
    rides.pause();
    api.state = {
      ...state(last: 21),
      'last_measured_at': '2026-01-01T10:00:13Z',
    };
    await rides.start();
    await t.pump();
    device.point(13);
    await t.pump(syncInterval);
    expect(api.to(point), isEmpty);
    expect(api.to(heartbeat), hasLength(1));
    device.point(18);
    await t.pump(syncInterval);
    expect(api.to(point).single.body?['message_no'], 22);
    finish();
  });

  testWidgets(
    'T11-03 · сворачивание и тайм-аут прекращают ожидание точки переноса',
    (t) async {
      await setup(state(source: false));
      unawaited(sender.claim());
      await t.pump();
      expect(device.events.hasListener, isTrue);
      rides.pause();
      await t.pump();
      expect(device.events.hasListener, isFalse);
      expect(sender.claiming, isFalse);
      await rides.start();
      unawaited(sender.claim());
      await t.pump();
      await t.pump(networkTimeout);
      expect(device.events.hasListener, isFalse);
      expect(sender.error?.code, 'location');
      expect(api.to(point), isEmpty);
      finish();
    },
  );

  testWidgets(
    'T06-03 · перенос только после действия, М25 подтверждает, конфликт останавливает прежнее устройство',
    (t) async {
      await setup(state(source: false));
      await t.pump(syncInterval);
      expect(device.checks, isEmpty);
      expect(api.to(heartbeat), isEmpty);
      expect(sender.canClaim, isTrue);
      api.replies[point] = (r) {
        api.state = state(last: 8);
        return {'accepted': true, 'last_message_no': 8};
      };
      final claim = sender.claim();
      await t.pump();
      device.point(8);
      await t.pump();
      await claim;
      expect(api.to(point).single.body?['claim_source'], isTrue);
      expect(api.to(point).single.body?['message_no'], 8);
      expect(device.checks, [true, false]);
      expect(rides.shift?['can_send_position'], isTrue);
      api.replies[point] = (_) {
        api.state = {
          ...state(source: false, last: 9),
          'can_claim_position': false,
        };
        throw const Problem('shift_conflict', 'Другое устройство', status: 409);
      };
      device.point(9);
      await t.pump();
      device.point(10);
      await t.pump(syncInterval);
      expect(rides.shift?['can_send_position'], isFalse);
      expect(api.to(point), hasLength(2));
      expect(api.to(heartbeat), isEmpty);
      finish();
    },
  );

  testWidgets('S04 · старый телефон вернул связь до получения точки переноса', (
    t,
  ) async {
    await setup(state(source: false));
    final claim = sender.claim();
    await t.pump();
    expect(device.events.hasListener, isTrue);
    api.state = {...state(source: false), 'can_claim_position': false};
    await rides.sync();
    await t.pump();
    expect(device.events.hasListener, isFalse);
    expect(sender.claiming, isFalse);
    device.point(10);
    await claim;
    expect(api.to(point), isEmpty);
    expect(api.to(heartbeat), isEmpty);
    finish();
  });

  testWidgets(
    'T11-03 · нет разрешения либо нет данных о точности, есть только связь',
    (t) async {
      await setup(state());
      device.events.addError(const Problem('location', 'Доступ отозван'));
      await t.pump();
      device.deny = true;
      unawaited(sender.requestAccess());
      await t.pump();
      expect(device.checks, [false, true]);
      await t.pump(syncInterval);
      expect(sender.error?.code, 'location');
      device.deny = false;
      unawaited(sender.requestAccess());
      await t.pump();
      expect(device.checks, [false, true, true]);
      device.point(8, valid: false);
      await t.pump(syncInterval);
      expect(api.to(point), isEmpty);
      expect(api.to(heartbeat), hasLength(2));
      finish();
    },
  );

  for (final source in [true, false]) {
    testWidgets(
      'S04 · симулятор исключает любой параллельный GPS, текущая сессия $source',
      (t) async {
        await setup(state(type: 'simulator', source: source));
        await sender.claim();
        device.point(9);
        await t.pump(const Duration(seconds: 12));
        expect(api.to(point), isEmpty);
        expect(api.to(heartbeat), isEmpty);
        expect(device.checks, isEmpty);
        expect(sender.canClaim, isFalse);
        finish();
      },
    );
  }
}
