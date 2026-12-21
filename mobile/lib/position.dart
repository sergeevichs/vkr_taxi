import 'dart:async';
import 'dart:math';

import 'package:flutter/foundation.dart';
import 'package:geolocator/geolocator.dart';

import 'api.dart';
import 'rides.dart';

const _locationProblem = Problem(
  'location',
  'Проверьте доступ к точной геолокации и включите определение местоположения.',
);

class PhoneLocation {
  const PhoneLocation();

  Future<void> prepare({required bool ask}) async {
    try {
      if (!await Geolocator.isLocationServiceEnabled()) throw _locationProblem;
      var permission = await Geolocator.checkPermission();
      if (permission == LocationPermission.denied && ask) {
        permission = await Geolocator.requestPermission();
      }
      if (permission != LocationPermission.always &&
          permission != LocationPermission.whileInUse) {
        throw _locationProblem;
      }
    } catch (_) {
      throw _locationProblem;
    }
  }

  Stream<Position> watch() => Geolocator.getPositionStream(
    locationSettings: AndroidSettings(
      accuracy: LocationAccuracy.high,
      intervalDuration: syncInterval,
    ),
  );
}

/// Один отправитель на весь экран водителя, включая вкладки машин и профиля.
class PositionSender extends ChangeNotifier {
  PositionSender(this.rides, {this.location = const PhoneLocation()}) {
    rides.addListener(update);
    update();
  }

  final Rides rides;
  final PhoneLocation location;
  int? _shift;
  int _revision = 0;
  int _last = 0;
  bool _sending = false;
  bool _disposed = false;
  bool claiming = false;
  Problem? error;
  StreamSubscription<Position>? _subscription;
  StreamIterator<Position>? _claimPoint;
  Timer? _timer;
  Position? _latest;
  DateTime? _acceptedAt;
  bool _firstPoint = false;
  bool get _enabled =>
      rides.available &&
      rides.driverError == null &&
      rides.onShift &&
      rides.shift?['position_source'] == 'device';
  bool get _source => _enabled && rides.shift?['can_send_position'] == true;
  bool get canClaim =>
      _enabled &&
      rides.shift?['can_claim_position'] == true &&
      !claiming &&
      !_sending;
  bool _valid(int version) => !_disposed && version == _revision;
  void _changed() {
    if (!_disposed) notifyListeners();
  }

  // Отброшенная сервером точка из будущего не должна блокировать новые замеры.
  void _recordAccepted(DateTime time) {
    if (_acceptedAt != null && !time.isAfter(_acceptedAt!)) return;
    _acceptedAt = time;
    if (_latest?.timestamp.isAfter(time) == false) _latest = null;
  }

  void update() {
    final number = _source ? rides.shift!['shift_no'] as int : null;
    if (number == null) {
      if (_shift != null ||
          claiming &&
              (!_enabled || rides.shift?['can_claim_position'] != true)) {
        _stop();
      }
      return;
    }
    final starting = number != _shift;
    if (starting) {
      _stop();
      _shift = number;
      _last = 0;
    }
    _last = max(_last, (rides.shift?['last_message_no'] as int?) ?? 0);
    final measured = rides.shift?['last_measured_at'] as String?;
    if (measured != null) _recordAccepted(DateTime.parse(measured));
    if (!starting) return;
    _firstPoint = _acceptedAt == null;
    _timer = Timer(syncInterval, _tick);
    unawaited(_watch(_revision, ask: false));
  }

  void _stop() {
    ++_revision;
    _shift = null;
    _latest = null;
    _acceptedAt = null;
    error = null;
    claiming = false;
    _timer?.cancel();
    _timer = null;
    unawaited(_subscription?.cancel());
    _subscription = null;
    unawaited(_claimPoint?.cancel());
    _claimPoint = null;
  }

  @override
  void dispose() {
    _disposed = true;
    rides.removeListener(update);
    _stop();
    super.dispose();
  }

  Future<void> requestAccess() async {
    if (!_source) return;
    final version = ++_revision;
    final previous = _subscription;
    _subscription = null;
    _latest = null;
    if (previous != null) await previous.cancel();
    if (_source && _valid(version)) await _watch(version, ask: true);
  }

  Future<void> _watch(int version, {required bool ask}) async {
    void failed() {
      if (!_valid(version)) return;
      _latest = null;
      error = _locationProblem;
      _changed();
    }

    try {
      await location.prepare(ask: ask);
      if (!_valid(version) || !_source) return;
      error = null;
      _changed();
      _subscription = location.watch().listen(
        (sample) {
          if (!_valid(version) || !_source) return;
          if (!sample.hasAccuracy ||
              !sample.accuracy.isFinite ||
              sample.accuracy < 0 ||
              !sample.latitude.isFinite ||
              !sample.longitude.isFinite) {
            failed();
            return;
          }
          final previous = _latest?.timestamp ?? _acceptedAt;
          if (previous != null && !sample.timestamp.isAfter(previous)) return;
          _latest = sample;
          if (_firstPoint && !_sending) _tick();
        },
        onError: (Object _) {
          if (_valid(version)) {
            _subscription = null;
            failed();
          }
        },
        onDone: () {
          if (_valid(version)) {
            _subscription = null;
            failed();
          }
        },
        cancelOnError: true,
      );
    } catch (_) {
      failed();
    }
  }

  void _tick() {
    if (_disposed || !_source || _shift == null) return;
    _timer?.cancel();
    _timer = Timer(syncInterval, _tick);
    if (_sending) return;
    final sample = _latest;
    _latest = null;
    if (sample != null) _firstPoint = false;
    unawaited(_post(_revision, _shift!, sample, claim: false));
  }

  Future<void> _post(
    int version,
    int number,
    Position? sample, {
    required bool claim,
  }) async {
    _sending = true;
    try {
      if (sample == null) {
        await rides.session.request(
          'POST',
          '/driver/heartbeat',
          body: {'shift_no': number},
        );
      } else {
        final result = await rides.session.request(
          'PUT',
          '/driver/position',
          body: {
            'source': 'device',
            'shift_no': number,
            'message_no': ++_last,
            'measured_at': sample.timestamp.toUtc().toIso8601String(),
            'latitude': sample.latitude,
            'longitude': sample.longitude,
            'accuracy_m': sample.accuracy,
            if (claim) 'claim_source': true,
          },
        );
        if (!_valid(version)) return;
        _last = max(_last, (result['last_message_no'] as int?) ?? 0);
        if (result['accepted'] == true) {
          _recordAccepted(sample.timestamp);
          error = null;
        } else {
          error = const Problem(
            'position_rejected',
            'Точка не принята. Проверьте часы и точность геолокации.',
          );
        }
      }
      if (_valid(version) && (claim || rides.shift?['has_contact'] != true)) {
        await rides.sync();
      }
    } on Problem catch (e) {
      if (!_valid(version)) return;
      if (e.code == 'shift_conflict') {
        _stop();
        await rides.sync();
      } else {
        error = e;
      }
    } finally {
      _sending = false;
      _changed();
    }
  }

  Future<void> claim() async {
    if (!canClaim) return;
    final number = rides.shift!['shift_no'];
    final version = ++_revision;
    claiming = true;
    _changed();
    bool valid() =>
        _valid(version) &&
        _enabled &&
        rides.shift?['shift_no'] == number &&
        rides.shift?['can_claim_position'] == true;
    try {
      await location.prepare(ask: true);
      if (!valid()) return;
      final points = _claimPoint = StreamIterator(location.watch());
      late final Position sample;
      try {
        if (!await points.moveNext().timeout(networkTimeout)) {
          throw _locationProblem;
        }
        sample = points.current;
      } finally {
        if (_claimPoint == points) {
          _claimPoint = null;
          unawaited(points.cancel());
        }
      }
      if (!valid()) return;
      if (!sample.hasAccuracy) throw _locationProblem;
      _last = rides.shift?['last_message_no'] ?? 0;
      await _post(version, number, sample, claim: true);
    } catch (_) {
      if (valid()) error = _locationProblem;
    } finally {
      if (_valid(version)) {
        claiming = false;
        _changed();
      }
    }
  }
}
