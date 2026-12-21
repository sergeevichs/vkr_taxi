import 'dart:async';

import 'package:geolocator/geolocator.dart';
import 'package:kasimov_taxi/api.dart';
import 'package:kasimov_taxi/position.dart';

class Device extends PhoneLocation {
  final events = StreamController<Position>.broadcast();
  final checks = <bool>[];
  bool deny = false;

  @override
  Future<void> prepare({required bool ask}) async {
    checks.add(ask);
    if (deny) throw const Problem('location', 'Нет разрешения');
  }

  @override
  Stream<Position> watch() => events.stream;

  void point(int second, {double accuracy = 9, bool valid = true}) {
    events.add(
      Position(
        longitude: 41.3891433,
        latitude: 54.9370969,
        timestamp: DateTime.utc(2026, 1, 1, 10, 0, second),
        accuracy: accuracy,
        hasAccuracy: valid,
        altitude: 0,
        altitudeAccuracy: 0,
        heading: 0,
        headingAccuracy: 0,
        speed: 0,
        speedAccuracy: 0,
      ),
    );
  }
}
