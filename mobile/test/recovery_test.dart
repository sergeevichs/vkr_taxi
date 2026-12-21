import 'dart:async';
import 'dart:convert';

import 'package:flutter_test/flutter_test.dart';
import 'package:kasimov_taxi/api.dart';
import 'package:kasimov_taxi/rides.dart';
import 'package:kasimov_taxi/session.dart';

import 'support.dart';

void main() {
  late Stand api;
  late MemoryVault vault;
  late AccountSession session;
  late Rides rides;

  setUp(() async {
    vault = MemoryVault();
    api = Stand();
    session = await enter(api, vault);
    rides = Rides(session);
    await rides.start();
    addTearDown(rides.dispose);
  });

  test(
    'T10-03 · два нажатия, обрыв, проверка М05, М09 с тем же К, М11, М10',
    () async {
      final reply = Completer<Json>();
      api.replies['/orders'] = (_) => reply.future;
      final first = rides.placeOrder(81);
      final second = rides.placeOrder(82);
      await Future<void>.delayed(Duration.zero);
      expect(api.to('/orders'), hasLength(1));
      expect(rides.registering, isTrue);
      reply.completeError(Problem.offline);
      await Future.wait([first, second]);
      expect(rides.registering, isTrue);
      final key = api.to('/orders').single.key;
      expect(api.to('/orders').single.body, {'quote_id': 81});
      expect(rides.order, isNull);
      rides.pause();
      final restored = AccountSession(api, vault, onEnd: (_) {});
      final client = Rides(restored);
      addTearDown(client.dispose);
      final n = api.calls.length;
      expect(await restored.restore(), isTrue);
      api.replies['/orders'] = (_) => {
        'order_id': 102,
        'status': 'searching',
        'version': 1,
      };
      api.replies['/orders/102'] = (_) =>
          order(id: 102, version: 4, status: 'completed');
      api.active = order(id: 107, version: 1);
      await client.start();
      expect(api.calls.skip(n).map((c) => c.path), [
        '/me',
        '/orders',
        '/orders/102',
        '/orders/active',
      ]);
      expect(api.to('/orders').last.key, key);
      expect(api.to('/orders').last.body, {'quote_id': 81});
      expect(client.order?['order_id'], 107);
      expect(client.registering, isFalse);
      expect(vault.entries['commands.1'], isNull);
    },
  );

  test('T10-03 · после утраты ответа М11 ключ остаётся, пустой М10 не отменяет М09', () async {
    api.replies['/orders'] = (_) => {'order_id': 102};
    api.replies['/orders/102'] = (_) => throw Problem.offline;
    await rides.placeOrder(81);
    expect(rides.registering, isTrue);
    api.replies['/orders/102'] = (_) =>
        order(id: 102, status: 'waiting', version: 3);
    await rides.sync();
    expect(api.to('/orders').map((r) => r.key).toSet(), hasLength(1));
    expect(rides.registering, isFalse);
    expect(rides.order?['status'], 'waiting');
    expect(rides.order?['version'], 3);
  });

  for (final hasQuote in [true, false]) {
    test(
      'T06-05 · нет ключа, М10 и М12 до решения, сохранённый расчёт $hasQuote',
      () async {
        rides.pause();
        vault.entries['commands.1'] = jsonEncode({
          '/orders': {
            'method': 'POST',
            'body': {if (hasQuote) 'quote_id': 81},
          },
        });
        final restored = AccountSession(api, vault, onEnd: (_) {});
        final client = Rides(restored);
        addTearDown(client.dispose);
        await restored.restore();
        final n = api.calls.length;
        api.replies['/orders'] = (c) {
          if (c.method == 'GET') {
            return {
              'items': [order(id: 102, status: 'cancelled')],
            };
          }
          throw const Problem(
            'quote_already_used',
            'Уже оформлен',
            status: 409,
            details: {'order_id': 102},
          );
        };
        api.replies['/orders/102'] = (_) => order(id: 102, status: 'cancelled');
        await client.start();
        expect(api.calls.skip(n).take(2).map((c) => c.path), [
          '/orders/active',
          '/orders',
        ]);
        final posts = api.to('/orders').where((c) => c.method == 'POST');
        if (hasQuote) {
          expect(posts.single.key, isNotNull);
          expect(client.order?['order_id'], 102);
          expect(client.order?['status'], 'cancelled');
        } else {
          expect(posts, isEmpty);
          expect(client.bookingError?.code, 'check_history');
        }
        expect(client.registering, isFalse);
      },
    );
  }

  for (final code in [
    'quote_expired',
    'quote_not_confirmable',
    'routing_unavailable',
    'no_driver',
  ]) {
    test(
      'T06-04 · окончательный отказ $code не создаёт новый заказ при сверке',
      () async {
        api.replies['/orders'] = (_) => throw Problem(
          code,
          'Повторите расчёт',
          status: code == 'routing_unavailable' ? 503 : 409,
        );
        await rides.placeOrder(81);
        await rides.sync();
        expect(rides.bookingError?.code, code);
        expect(rides.registering, isFalse);
        expect(api.to('/orders'), hasLength(1));
      },
    );
  }

  test('G01 · при новом входе М09 не отправляется за другую запись', () async {
    api.replies['/orders'] = (_) => throw Problem.offline;
    await rides.placeOrder(81);
    rides.reset();
    await session.clear();
    api.me = account(id: 2);
    await session.verify(12, 'model', null);
    await rides.start();
    expect(api.to('/orders'), hasLength(1));
    expect(rides.registering, isFalse);
    expect(rides.order, isNull);
    rides.reset();
    await session.clear();
    api.me = account();
    await session.verify(13, 'model', null);
    api.replies['/me'] = (_) => throw Problem.offline;
    await rides.start();
    expect(api.to('/orders'), hasLength(1));
    expect(rides.registering, isTrue);
  });
}
