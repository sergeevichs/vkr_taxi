import 'dart:async';

import 'package:flutter_test/flutter_test.dart';
import 'package:kasimov_taxi/api.dart';
import 'package:kasimov_taxi/session.dart';

const serverTime = '2026-01-01T10:00:00Z';
const oldTokens = {'access_token': 'old', 'refresh_token': 'first'};
const newTokens = {'access_token': 'new', 'refresh_token': 'second'};

Json account({int id = 1, bool approved = false}) => {
  'id': id,
  'name': 'Участник $id',
  'phone': '+7${id.toString().padLeft(10, '0')}',
  'driver_review_status': approved ? 'approved' : null,
};
Json closedShift() => {
  'shift_state': 'closed',
  'shift_no': 0,
  'server_time': serverTime,
};
Json order({
  int id = 101,
  int version = 7,
  String status = 'searching',
  Json? assignment,
  String time = serverTime,
}) => {
  'order_id': id,
  'version': version,
  'status': status,
  'assignment': assignment,
  'server_time': time,
  'allowed_actions': ['cancel'],
  'created_at': serverTime,
  'price_rub': 175,
  'distance_m': 1780,
  'duration_s': 325,
  'pickup': {
    'display_address': 'Касимов, Соборная площадь, 13Б',
    'point': {
      'type': 'Point',
      'coordinates': [41.3891433, 54.9370969],
    },
  },
  'dropoff': {
    'display_address': 'Касимов, Советская улица, 134',
    'point': {
      'type': 'Point',
      'coordinates': [41.4095532, 54.9470105],
    },
  },
};

class MemoryVault implements Vault {
  final entries = <String, String>{};
  bool fail = false;
  @override
  Future<String?> read(String name) async => entries[name];
  @override
  Future<void> save(String name, String? value) async {
    if (fail) throw Problem.storage;
    if (value == null) {
      entries.remove(name);
    } else {
      entries[name] = value;
    }
  }
}

typedef Call = ({
  String method,
  String path,
  String? token,
  Json? body,
  String? key,
  Map<String, String>? query,
});
typedef Reply = FutureOr<Json> Function(Call request);

class Stand implements Gateway {
  Stand({Json? user}) : me = user ?? account();
  Json me;
  Json? active;
  Json state = closedShift();
  final replies = <String, Reply>{};
  final calls = <Call>[];
  final events = StreamController<Json>.broadcast();
  bool webSocket = false;
  int connects = 0;
  bool ended = false;

  List<Call> to(String path) => calls.where((c) => c.path == path).toList();

  @override
  Future<Json> send(
    String method,
    String path, {
    String? token,
    Json? body,
    String? key,
    Map<String, String>? query,
  }) async {
    final call = (
      method: method,
      path: path,
      token: token,
      body: body,
      key: key,
      query: query,
    );
    calls.add(call);
    final custom = replies[path];
    if (custom != null) return custom(call);
    if (active != null && path == '/orders/${active!['order_id']}') {
      return active!;
    }
    return switch (path) {
      '/auth/otp/request' => {
        'challenge_id': 18,
        'expires_at': '2026-01-01T10:05:00Z',
        'resend_at': '2026-01-01T10:01:00Z',
        'server_time': serverTime,
      },
      '/auth/otp/verify' => {'account': me, 'tokens': oldTokens},
      '/auth/refresh' => newTokens,
      '/auth/logout' || '/me/deactivate' => <String, dynamic>{},
      '/me' => me,
      '/orders/active' => {'order': active, 'server_time': serverTime},
      '/driver/state' => state,
      '/driver/vehicles' => {'items': []},
      '/driver/profile' => {
        'profile': me['driver_review_status'] == null
            ? null
            : {'review_status': me['driver_review_status'], 'name': me['name']},
      },
      _ => throw StateError('Неожиданный запрос $method $path'),
    };
  }

  @override
  Future<SignalLink> connect(String token) async {
    connects++;
    if (!webSocket) throw Problem.offline;
    return SignalLink(events.stream, () async {});
  }

  @override
  void close() {
    ended = true;
    unawaited(events.close());
  }
}

Future<AccountSession> enter(
  Stand api,
  MemoryVault vault, {
  void Function(Problem?)? onEnd,
}) async {
  final session = AccountSession(api, vault, onEnd: onEnd ?? (_) {});
  await session.verify(18, 'model', null);
  return session;
}

Future<void> tapText(WidgetTester tester, String text) async {
  final target = find.text(text);
  await tester.ensureVisible(target);
  await tester.pumpAndSettle();
  await tester.tap(target);
  await tester.pumpAndSettle();
}
