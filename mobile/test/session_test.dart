import 'dart:async';
import 'dart:convert';

import 'package:flutter_test/flutter_test.dart';
import 'package:kasimov_taxi/api.dart';
import 'package:kasimov_taxi/session.dart';

import 'support.dart';

void main() {
  late Stand api;
  late MemoryVault vault;
  late AccountSession session;
  late List<Problem?> ends;
  setUp(() async {
    ends = [];
    api = Stand(user: account(approved: true));
    vault = MemoryVault();
    session = await enter(api, vault, onEnd: ends.add);
  });

  test('G01 · URL без открытого протокола, пути или учётных данных', () {
    for (final raw in [
      'http://localhost',
      'https://host/name',
      'https://user@host',
      'https://host?q=x',
      'https://host#abc',
    ]) {
      expect(() => TaxiApi(Uri.parse(raw)), throwsFormatException);
    }
  });

  test(
    'М03 · два параллельных 401, одно продление, прежний UUID и тело',
    () async {
      final delayed = Completer<Json>();
      api.replies['/auth/refresh'] = (_) => delayed.future;
      api.replies['/orders'] = (c) {
        expect(vault.entries['commands.1'], contains(c.key));
        if (c.token == 'old') throw Problem.expired;
        return {'order_id': 91};
      };
      api.replies['/me'] = (c) {
        if (c.token == 'old') throw Problem.expired;
        return api.me;
      };
      final post = session.command('/orders', body: {'quote_id': 10});
      final get = session.updateAccount();
      await Future<void>.delayed(Duration.zero);
      expect(api.to('/auth/refresh'), hasLength(1));
      delayed.complete(newTokens);
      await get;
      expect((await post)['order_id'], 91);
      final calls = api.to('/orders');
      expect(calls.map((r) => r.token), ['old', 'new']);
      expect(calls.first.key, isNotNull);
      expect(calls.last.key, calls.first.key);
      expect(calls.last.body, {'quote_id': 10});
      expect(vault.entries.containsKey('commands.1'), isFalse);
      expect(ends, isEmpty);
    },
  );

  test('М03 · повторный отказ завершает вход без третьей попытки', () async {
    api.replies['/me'] = (_) => throw Problem.expired;
    await expectLater(session.updateAccount(), throwsA(Problem.expired));
    expect(api.to('/me'), hasLength(2));
    expect(api.to('/auth/refresh'), hasLength(1));
    expect(ends, [Problem.expired]);
    expect(vault.entries, isEmpty);
  });

  test('М03, М05 · ротация не теряется при обрыве повторного чтения', () async {
    await session.setDriver(true);
    api.replies['/me'] = (c) =>
        throw (c.token == 'old' ? Problem.expired : Problem.offline);
    final first = AccountSession(api, vault, onEnd: ends.add);
    await expectLater(first.restore(), throwsA(Problem.offline));
    expect(first.signedIn, isFalse);
    expect(jsonDecode(vault.entries['session']!)['tokens'], newTokens);
    api.replies.remove('/me');
    final second = AccountSession(api, vault, onEnd: ends.add);
    expect(await second.restore(), isTrue);
    expect(second.driver, isTrue);
    expect(api.to('/me').last.token, 'new');
    expect(api.to('/auth/refresh'), hasLength(1));
    api.me = account();
    expect(await AccountSession(api, vault, onEnd: ends.add).restore(), isTrue);
    final notApproved = AccountSession(api, vault, onEnd: ends.add);
    await notApproved.restore();
    expect(notApproved.driver, isFalse);
  });

  test(
    'М05 · подмена владельца в ответе закрывает сохранённый сеанс',
    () async {
      api.me = account(id: 2);
      final restored = AccountSession(api, vault, onEnd: ends.add);
      expect(await restored.restore(), isFalse);
      expect(restored.signedIn, isFalse);
      expect(vault.entries, isEmpty);
    },
  );

  test('М04 · после смены записи старое продление игнорируется', () async {
    final delayed = Completer<Json>();
    api.replies['/auth/refresh'] = (_) => delayed.future;
    final lateResponse = session.refresh('old');
    await session.clear();
    api.me = account(id: 2);
    await session.verify(12, 'model', null);
    delayed.complete(newTokens);
    await expectLater(lateResponse, throwsA(Problem.changed));
    expect(session.userId, 2);
    expect(session.access, 'old');
    expect(jsonDecode(vault.entries['session']!)['owner'], 2);
  });

  test('М06 · потеря ответа, отказ сессии, локальный выход', () async {
    api.replies['/me/deactivate'] = (_) => throw Problem.offline;
    await expectLater(
      session.command('/me/deactivate'),
      throwsA(Problem.offline),
    );
    api.replies['/me/deactivate'] = (_) => throw Problem.expired;
    api.replies['/auth/refresh'] = (_) => throw Problem.expired;
    await expectLater(
      session.command('/me/deactivate'),
      throwsA(Problem.expired),
    );
    expect(ends, [Problem.expired]);
    expect(session.signedIn, isFalse);
    expect(vault.entries['session'], isNull);
    final calls = api.to('/me/deactivate');
    expect(calls.first.key, calls.last.key);
  });

  test(
    'К · после обрыва ключ доступен только владельцу и тому же намерению',
    () async {
      const body = {'quote_id': 84};
      api.replies['/orders'] = (_) => throw Problem.offline;
      await expectLater(
        session.command('/orders', body: body),
        throwsA(Problem.offline),
      );
      final key = api.to('/orders').single.key;
      await session.clear();
      api.me = account(id: 2);
      await session.verify(12, 'model', null);
      expect(session.pending('/orders'), isNull);
      await session.clear();
      api.me = account();
      await session.verify(13, 'model', null);
      expect(session.pending('/orders')?['key'], key);
      await expectLater(
        session.command('/orders', body: {'quote_id': 1}),
        throwsA(isA<Problem>().having((e) => e.code, 'code', 'unresolved')),
      );
      api.replies['/orders'] = (_) => {'order_id': 101};
      await session.command('/orders', body: body);
      expect(api.to('/orders').map((r) => r.key), [key, key]);
      expect(session.pending('/orders'), isNull);
      await session.command('/orders', body: {'quote_id': 85});
      expect(api.to('/orders').last.key, isNot(key));
    },
  );

  test(
    'К · команда без записи ключа в защищённое хранилище не отправляется',
    () async {
      vault.fail = true;
      await expectLater(
        session.command('/orders/101/cancel'),
        throwsA(Problem.storage),
      );
      expect(api.to('/orders/101/cancel'), isEmpty);
    },
  );
}
