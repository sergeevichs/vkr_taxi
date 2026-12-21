import 'dart:async';

import 'package:flutter/foundation.dart';

import 'api.dart';
import 'session.dart';

bool finished(Json? order) => const {
  'completed',
  'cancelled',
  'unfulfilled',
  'interrupted',
}.contains(order?['status']);

class Rides extends ChangeNotifier {
  Rides(this.session);

  final AccountSession session;
  Json? order;
  Json? shift;
  Problem? passengerError;
  Problem? bookingError;
  Problem? driverError;
  Problem? commandError;
  Problem? vehiclesError;
  List<Json> vehicles = [];
  bool loadingVehicles = false;
  bool driverBusy = false;
  int _vehiclesRequest = 0;
  Deadline? offerEnds;
  Deadline? waitingEnds;
  Json? get vehicle => vehicles
      .where((c) => c['vehicle_id'] == shift?['selected_vehicle_id'])
      .firstOrNull;
  bool get driverReady =>
      available &&
      shift != null &&
      driverError == null &&
      !driverBusy &&
      session.pendingDriver == null;
  bool connected = false;
  bool checked = false;
  bool get available => _active && checked;
  bool get hasOrder => order != null && !finished(order);
  bool get registering =>
      _newQuote != null || session.pending('/orders') != null;
  bool get onShift => shift != null && shift!['shift_state'] != 'closed';
  final Map<int, int> _versions = {};

  int? _known;
  int? _newQuote;
  int _revision = 0;
  int _orderRequest = 0;
  bool _active = false;
  bool _again = false;
  Future<void>? _reading;
  Timer? _timer;
  Timer? _retry;
  SignalLink? _link;
  StreamSubscription<Json>? _subscription;
  bool _valid(int id) => _active && id == _revision && session.signedIn;

  Future<void> start() async {
    if (_active || !session.signedIn) return;
    _active = true;
    final id = ++_revision;
    _timer = Timer.periodic(syncInterval, (_) {
      if (_reading == null &&
          (hasOrder ||
              registering ||
              onShift ||
              !connected ||
              passengerError != null ||
              driverError != null ||
              session.driver)) {
        unawaited(sync());
      }
    });
    unawaited(_connect(id));
    await sync();
  }

  void pause({bool silent = false}) {
    _active = false;
    ++_revision;
    _reading = null;
    _again = false;
    checked = false;
    connected = false;
    _timer?.cancel();
    _retry?.cancel();
    unawaited(_subscription?.cancel());
    unawaited(_link?.close());
    _link = null;
    _subscription = null;
    if (!silent) notifyListeners();
  }

  void reset() {
    pause(silent: true);
    _versions.clear();
    _known = null;
    _newQuote = null;
    bookingError = null;
    order = shift = null;
    vehicles = [];
    ++_vehiclesRequest;
    driverBusy = loadingVehicles = false;
    commandError = vehiclesError = null;
    offerEnds = waitingEnds = null;
    driverError = passengerError = null;
    notifyListeners();
  }

  @override
  void dispose() {
    pause(silent: true);
    ++_vehiclesRequest;
    super.dispose();
  }

  Future<void> _connect(int id) async {
    if (!_valid(id)) return;
    try {
      final link = await session.api.connect(session.access);
      if (!_valid(id)) {
        await link.close();
        return;
      }
      _link = link;
      connected = true;
      _subscription = link.events.listen(
        (data) {
          if (_valid(id)) signal(data);
        },
        onError: (Object _) => _disconnected(id),
        onDone: () => _disconnected(id),
        cancelOnError: true,
      );
      notifyListeners();
      await sync();
    } catch (_) {
      _disconnected(id);
    }
  }

  void _disconnected(int id) {
    if (!_valid(id)) return;
    final wasConnected = connected;
    connected = false;
    _subscription = null;
    unawaited(_link?.close());
    _link = null;
    if (wasConnected) {
      // Перечитать по HTTP. Устаревший доступ обновляется через М03 один раз.
      unawaited(sync());
    }
    _retry?.cancel();
    _retry = Timer(syncInterval, () => _connect(id));
    notifyListeners();
  }

  void signal(Json data) {
    if (!_active) return;
    if (data['type'] != 'sync_required') {
      final oid = data['order_id'], version = data['version'];
      if (oid is! int || version is! int || version <= (_versions[oid] ?? 0)) {
        return;
      }
    }
    unawaited(sync());
  }

  Future<void> sync() {
    if (!_active || !session.signedIn) return Future.value();
    if (_reading != null) {
      _again = true;
      return _reading!;
    }
    return _reading = _read(_revision);
  }

  Future<void> _read(int id) async {
    try {
      do {
        _again = false;
        await Future.wait([_passenger(id), if (session.approved) _driver(id)]);
        if (!_valid(id)) return;
        checked = true;
        notifyListeners();
      } while (_again && _valid(id));
    } finally {
      if (id == _revision) _reading = null;
    }
  }

  bool _mayRead(Json next) =>
      (next['version'] as int) >= (_versions[next['order_id']] ?? 0);
  void _remember(Json next) =>
      _versions[next['order_id'] as int] = next['version'] as int;

  void _applyOrder(Json next) {
    if (!_mayRead(next)) return;
    final old = order;
    if (old != null &&
        old['order_id'] == next['order_id'] &&
        old['version'] == next['version']) {
      final before = old['assignment'] as Json?;
      final after = next['assignment'] as Json?;
      if (before?['assignment_id'] != after?['assignment_id'] ||
          before?['kind'] != after?['kind']) {
        return;
      }
      final previous = before?['eta_updated_at'];
      final incoming = after?['eta_updated_at'];
      if (previous != null &&
          incoming != null &&
          DateTime.parse(incoming).isBefore(DateTime.parse(previous))) {
        return;
      }
      if (DateTime.parse(next['server_time'])
          .isBefore(DateTime.parse(old['server_time']))) {
        return;
      }
    }
    order = next;
    _remember(next);
    _known = finished(next) ? null : next['order_id'];
  }

  Future<void> placeOrder(int quoteId) {
    if (!available || registering || hasOrder || onShift) return Future.value();
    ++_orderRequest;
    _newQuote = quoteId;
    bookingError = null;
    notifyListeners();
    return sync();
  }

  // Сохранённое намерение удаляем только после получения карточки и М10.
  Future<int?> _register(int id) async {
    const path = '/orders';
    final old = session.pending(path);
    final quoteId = _newQuote ?? old?['body']?['quote_id'];
    if (old != null) {
      if (!session.ownerChecked) await session.updateAccount();
      if (!_valid(id)) return null;
      if (old['key'] == null || quoteId == null) {
        await session.request('GET', '/orders/active');
        if (!_valid(id)) return null;
        await session.request('GET', '/orders');
        if (!_valid(id)) return null;
        if (quoteId == null) {
          await session.finish(path);
          if (_valid(id)) {
            bookingError = const Problem(
              'check_history',
              'Проверьте историю. Повторно заказ не отправлен.',
            );
          }
          return null;
        }
      }
    }
    _newQuote = null;
    try {
      final receipt = await session.command(
        path,
        body: {'quote_id': quoteId},
        keep: true,
      );
      return receipt['order_id'] as int;
    } on Problem catch (e) {
      if (!_valid(id)) return null;
      if (e.code == 'quote_already_used' && e.details?['order_id'] is int) {
        return e.details!['order_id'] as int;
      }
      if (e.code == 'busy' ||
          (e.uncertain && e.code != 'routing_unavailable')) {
        rethrow;
      }
      await session.finish(path);
      if (_valid(id)) bookingError = e;
      return null;
    }
  }

  Future<void> _passenger(int id) async {
    final request = ++_orderRequest;
    bool valid() => _valid(id) && request == _orderRequest;
    try {
      final placed = registering ? await _register(id) : null;
      if (!valid()) return;
      if (placed != null) _known = placed;
      final known = _known;
      if (known != null) {
        final details = await session.request('GET', '/orders/$known');
        if (!valid()) return;
        if (details['order_id'] != known) throw Problem.invalid;
        _applyOrder(details);
        final cancel = '/orders/$known/cancel';
        if (session.pending(cancel) != null &&
            !details['allowed_actions'].contains('cancel')) {
          await session.finish(cancel);
          if (!valid()) return;
        }
      }
      if (_known == null || placed != null) {
        final active = await session.request('GET', '/orders/active');
        if (!valid()) return;
        final current = active['order'] as Json?;
        if (current != null) _applyOrder(current);
      }
      if (valid() && placed != null) await session.finish('/orders');
      if (valid()) passengerError = null;
    } on Problem catch (e) {
      if (valid()) passengerError = e;
    } catch (_) {
      if (valid()) passengerError = Problem.invalid;
    }
  }

  Future<void> _driver(int id) async {
    try {
      final data = await session.request('GET', '/driver/state');
      if (!_valid(id)) return;
      final jobs = [
        data['offer'],
        data['current'],
        data['next'],
      ].whereType<Json>();
      if (!jobs.every(_mayRead)) return;
      if (shift != null &&
          DateTime.parse(data['server_time'])
              .isBefore(DateTime.parse(shift!['server_time']))) {
        return;
      }
      for (final job in jobs) {
        _remember(job);
      }
      if (shift?['server_time'] != data['server_time'] ||
          shift?['offer']?['offer_id'] != data['offer']?['offer_id'] ||
          shift?['current']?['no_show_available_at'] !=
              data['current']?['no_show_available_at']) {
        final end = data['offer']?['expires_at'];
        final wait = data['current']?['no_show_available_at'];
        offerEnds = end == null ? null : Deadline(end, data['server_time']);
        waitingEnds = wait == null ? null : Deadline(wait, data['server_time']);
      }
      final previous = shift;
      shift = data;
      driverError = null;
      // М25 указывает выбранную машину, её исправность возвращает М16.
      bool breakdown(Json? state) =>
          state?['current']?['dispatcher_reason'] == 'breakdown';
      if (session.driver &&
          !driverBusy &&
          (!checked ||
              previous?['selected_vehicle_id'] != data['selected_vehicle_id'] ||
              breakdown(previous) != breakdown(data))) {
        unawaited(loadVehicles());
      }
    } on Problem catch (e) {
      if (_valid(id)) driverError = e;
    } catch (_) {
      if (_valid(id)) driverError = Problem.invalid;
    }
  }

  Future<void> loadVehicles() async {
    if (!_active || !session.approved) return;
    final request = ++_vehiclesRequest;
    loadingVehicles = true;
    vehiclesError = null;
    notifyListeners();
    try {
      final result = await session.request('GET', '/driver/vehicles');
      if (request == _vehiclesRequest) {
        vehicles = List<Json>.from(result['items'] as List);
      }
    } on Problem catch (e) {
      if (request == _vehiclesRequest) vehiclesError = e;
    } on TypeError {
      if (request == _vehiclesRequest) vehiclesError = Problem.invalid;
    } finally {
      if (request == _vehiclesRequest) {
        loadingVehicles = false;
        if (_active) notifyListeners();
      }
    }
  }

  Future<void> driverCommand(
    String path, {
    Json? body,
    String method = 'POST',
    bool retry = false,
    int? orderId,
  }) async {
    final sessionId = session.epoch;
    if (!driverReady &&
        !(retry && available && !driverBusy && session.pendingDriver == path)) {
      return;
    }
    driverBusy = true;
    commandError = null;
    notifyListeners();
    try {
      await session.command(path, body: body, method: method, orderId: orderId);
    } on Problem catch (e) {
      if (session.epoch == sessionId) commandError = e;
    } finally {
      if (session.epoch == sessionId) {
        await Future.wait([
          sync(),
          if (path.startsWith('/driver/vehicles') ||
              path.startsWith('/driver/shift') ||
              path == '/driver/selected-vehicle' ||
              path.endsWith('/breakdown'))
            loadVehicles(),
        ]);
        if (session.epoch == sessionId) {
          driverBusy = false;
          if (_active) notifyListeners();
        }
      }
    }
  }

  Future<void> retryDriver() async {
    final path = session.pendingDriver;
    if (path == null) return;
    final intent = session.pending(path)!;
    await driverCommand(
      path,
      method: intent['method'],
      body: intent['body'],
      retry: true,
    );
  }

  Future<void> follow(int orderId) {
    _known = orderId;
    ++_orderRequest;
    return sync();
  }

  void dismiss() {
    if (!finished(order)) return;
    order = null;
    notifyListeners();
  }
}
