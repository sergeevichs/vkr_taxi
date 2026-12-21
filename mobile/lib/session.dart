import 'dart:async';
import 'dart:convert';

import 'package:flutter_secure_storage/flutter_secure_storage.dart';
import 'package:uuid/uuid.dart';

import 'api.dart';

abstract interface class Vault {
  Future<String?> read(String name);
  Future<void> save(String name, String? value);
}

class SecureVault implements Vault {
  SecureVault(this.server);
  final String server;
  final _storage = const FlutterSecureStorage();

  String _key(String name) => 'taxi.$server.$name';

  @override
  Future<String?> read(String name) async {
    try {
      return await _storage.read(key: _key(name));
    } catch (_) {
      throw Problem.storage;
    }
  }

  @override
  Future<void> save(String name, String? value) async {
    try {
      if (value == null) {
        await _storage.delete(key: _key(name));
      } else {
        await _storage.write(key: _key(name), value: value);
      }
    } catch (_) {
      throw Problem.storage;
    }
  }
}

class AccountSession {
  AccountSession(this.api, this.vault, {required this.onEnd});

  final Gateway api;
  final Vault vault;
  final void Function(Problem?) onEnd;
  int _epoch = 0;
  Json? _tokens;
  int? _restoringOwner;
  Json? account;
  bool driver = false;
  bool ownerChecked = false;
  Future<void>? _refresh;
  Future<void> _writes = Future.value();
  Map<String, Json> _pending = {};
  final _sending = <String>{};

  int get epoch => _epoch;
  int? get userId => account?['id'];
  bool get approved => account?['driver_review_status'] == 'approved';
  bool get signedIn => account != null && _tokens != null;
  String get access => _tokens!['access_token'];
  Json? pending(String action) => _pending[action];
  String? get pendingDriver =>
      _pending.keys.where((path) => path.startsWith('/driver/')).firstOrNull;

  void check(int version) {
    if (version != _epoch) throw Problem.changed;
  }

  Future<void> _store(String name, Json? data) {
    // Даже при позднем завершении записи новый вход или очистка остаются последними.
    final value = data == null ? null : jsonEncode(data);
    final write = _writes.then((_) => vault.save(name, value));
    _writes = write.catchError((_) {});
    return write;
  }

  Future<void> _persist() => _store('session', {
    'owner': userId ?? _restoringOwner,
    'driver': driver,
    'tokens': _tokens,
  });

  Future<void> _loadPending(int owner, int version) async {
    final raw = await vault.read('commands.$owner');
    check(version);
    try {
      _pending = raw == null
          ? {}
          : Map<String, Json>.from(jsonDecode(raw) as Json);
    } catch (_) {
      throw Problem.storage;
    }
  }

  Future<bool> restore() async {
    final version = ++_epoch;
    await _writes;
    final raw = await vault.read('session');
    check(version);
    if (raw == null) return false;
    try {
      final state = jsonDecode(raw) as Json;
      final owner = state['owner'] as int;
      _restoringOwner = owner;
      driver = state['driver'] == true;
      _tokens = state['tokens'] as Json;
      final actual = await request('GET', '/me');
      check(version);
      if (actual['id'] != owner) {
        await clear(Problem.expired);
        return false;
      }
      await _loadPending(owner, version);
      check(version);
      account = actual;
      ownerChecked = true;
      driver = driver && approved;
      _restoringOwner = null;
      return true;
    } on Problem {
      rethrow;
    } on Object {
      check(version);
      await clear(Problem.storage);
      return false;
    }
  }

  Future<void> verify(int challenge, String code, String? name) async {
    final version = _epoch;
    final data = await api.send(
      'POST',
      '/auth/otp/verify',
      body: {'challenge_id': challenge, 'code': code, 'name': ?name},
    );
    check(version);
    final next = ++_epoch;
    final user = data['account'] as Json;
    await _writes;
    await _loadPending(user['id'], next);
    check(next);
    account = user;
    ownerChecked = false;
    _tokens = data['tokens'] as Json;
    driver = false;
    try {
      await _persist();
      check(next);
    } on Problem {
      if (next == _epoch) await clear(Problem.storage);
      rethrow;
    }
  }

  Future<void> setDriver(bool value) async {
    if (value && !approved) return;
    final old = driver;
    final version = _epoch;
    driver = value;
    try {
      await _persist();
      check(version);
    } on Problem {
      if (version == _epoch) driver = old;
      rethrow;
    }
  }

  Future<void> updateAccount() async {
    final version = epoch;
    final data = await request('GET', '/me');
    check(version);
    if (data['id'] != userId) throw Problem.changed;
    account = data;
    ownerChecked = true;
    if (!approved) driver = false;
  }

  Future<void> _renew(int version) async {
    final fresh = await api.send(
      'POST',
      '/auth/refresh',
      body: {'refresh_token': _tokens!['refresh_token']},
    );
    check(version);
    _tokens = fresh;
    // Сохранить ротированный токен даже при последующем обрыве М05.
    await _persist();
    check(version);
  }

  Future<void> refresh(String previous) async {
    if (_tokens == null) throw Problem.expired;
    if (access != previous) return;
    final version = _epoch;
    try {
      await (_refresh ??= _renew(version));
      check(version);
    } on Problem catch (e) {
      if (version == _epoch &&
          (e.status == 401 || e.code == 'account_inactive')) {
        await clear(Problem.expired);
      }
      rethrow;
    } finally {
      if (version == _epoch) _refresh = null;
    }
  }

  Future<Json> request(
    String method,
    String path, {
    Json? body,
    String? key,
    Map<String, String>? query,
  }) async {
    if (_tokens == null) throw Problem.expired;
    final version = _epoch;
    for (int attempt = 0; attempt < 2; attempt++) {
      final previous = access;
      try {
        final data = await api.send(
          method,
          path,
          body: body,
          token: previous,
          key: key,
          query: query,
        );
        check(version);
        return data;
      } on Problem catch (e) {
        check(version);
        if (e.status == 401 && attempt == 0) {
          await refresh(previous);
          check(version);
          continue;
        }
        if (e.status == 401 || e.code == 'account_inactive') {
          await clear(Problem.expired);
        }
        rethrow;
      }
    }
    throw Problem.expired;
  }

  /// До отправки фиксируем намерение и ключ. М09 восстанавливается только владельцем.
  Future<Json> command(
    String path, {
    Json? body,
    String method = 'POST',
    bool keep = false,
    int? orderId,
  }) async {
    final version = _epoch;
    final owner = userId;
    if (owner == null) throw Problem.expired;
    if (!_sending.add(path)) {
      throw const Problem('busy', 'Действие уже выполняется.', status: 409);
    }
    try {
      final existing = _pending[path];
      if (existing != null &&
          (jsonEncode(existing['body']) != jsonEncode(body) ||
              method != existing['method'])) {
        throw const Problem(
          'unresolved',
          'Сначала проверьте результат предыдущей отправки.',
          status: 409,
        );
      }
      final intent = _pending[path] ??= {
        'method': method,
        'body': body,
        // Только для подписи повтора. В запрос попадут исходные путь и тело.
        'order_id': ?orderId,
      };
      intent['key'] ??= const Uuid().v4();
      await _store('commands.$owner', _pending);
      check(version);
      Json result;
      try {
        result = await request(method, path, body: body, key: intent['key']);
      } on Problem catch (e) {
        if (version == _epoch && !keep && !e.uncertain && e.status != 401) {
          await finish(path);
        }
        rethrow;
      }
      check(version);
      if (!keep) await finish(path);
      check(version);
      return result;
    } finally {
      if (version == _epoch) _sending.remove(path);
    }
  }

  Future<void> finish(String path) async {
    final owner = userId;
    if (owner == null || !_pending.containsKey(path)) return;
    final next = Map<String, Json>.of(_pending)..remove(path);
    _pending = next;
    await _store('commands.$owner', next.isEmpty ? null : next);
  }

  Future<void> clear([Problem? reason]) async {
    ++_epoch;
    _tokens = null;
    _restoringOwner = null;
    _refresh = null;
    account = null;
    ownerChecked = false;
    driver = false;
    _pending = {};
    _sending.clear();
    final saved = _store('session', null);
    onEnd(reason);
    await saved;
  }
}
