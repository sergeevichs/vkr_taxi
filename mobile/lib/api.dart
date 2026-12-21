import 'dart:async';
import 'dart:convert';
import 'dart:io';

typedef Json = Map<String, dynamic>;

const syncInterval = Duration(seconds: 5);
const networkTimeout = Duration(seconds: 10);

class Problem implements Exception {
  const Problem(
    this.code,
    this.message, {
    this.status = 0,
    this.details,
    this.retryAfter,
  });
  final String code;
  final String message;
  final int status;
  final Json? details;
  final int? retryAfter;

  bool get uncertain => status == 0 || status >= 500;
  static const offline = Problem(
    'offline',
    'Нет связи с сервером. Проверьте подключение.',
  );
  static const invalid = Problem(
    'response',
    'Сервер вернул неполные данные. Обновите экран.',
  );
  static const expired = Problem(
    'session_invalid',
    'Войдите заново.',
    status: 401,
  );
  static const storage = Problem(
    'storage',
    'Недоступно защищённое хранилище устройства.',
  );
  static const changed = Problem(
    'changed',
    'Сеанс изменился. Обновите данные.',
    status: 409,
  );

  @override
  String toString() => code;
}

class SignalLink {
  SignalLink(this.events, this.close);
  final Stream<Json> events;
  final Future<void> Function() close;
}

abstract interface class Gateway {
  Future<Json> send(
    String method,
    String path, {
    String? token,
    Json? body,
    String? key,
    Map<String, String>? query,
  });
  Future<SignalLink> connect(String token);
  void close();
}

class TaxiApi implements Gateway {
  TaxiApi(this.server, {String ca = ''}) {
    if (server.scheme != 'https' ||
        server.host.isEmpty ||
        server.userInfo.isNotEmpty ||
        server.hasQuery ||
        server.hasFragment ||
        (server.path.isNotEmpty && server.path != '/')) {
      throw const FormatException('Укажите HTTPS-адрес сервера без пути.');
    }
    final context = SecurityContext(withTrustedRoots: true);
    if (ca.isNotEmpty) context.setTrustedCertificatesBytes(base64Decode(ca));
    _client = HttpClient(context: context)
      ..connectionTimeout = networkTimeout
      // Uvicorn закрывает неактивное соединение через 5 с, как раз к М25.
      ..idleTimeout = const Duration(seconds: 4);
  }

  final Uri server;
  late final HttpClient _client;

  @override
  Future<Json> send(
    String method,
    String path, {
    String? token,
    Json? body,
    String? key,
    Map<String, String>? query,
  }) async {
    final uri = server.replace(path: '/api/v1$path', queryParameters: query);
    try {
      final request = await _client
          .openUrl(method, uri)
          .timeout(networkTimeout);
      request.followRedirects = false;
      request.headers.set(HttpHeaders.acceptHeader, 'application/json');
      if (token != null) {
        request.headers.set(HttpHeaders.authorizationHeader, 'Bearer $token');
      }
      if (key != null) request.headers.set('Idempotency-Key', key);
      if (body != null) {
        request.headers.contentType = ContentType.json;
        request.add(utf8.encode(jsonEncode(body)));
      }
      final response = await request.close().timeout(
        networkTimeout,
        onTimeout: () {
          request.abort();
          throw Problem.offline;
        },
      );
      final raw = await utf8.decoder
          .bind(response)
          .join()
          .timeout(networkTimeout);
      if (response.statusCode == 204) return {};
      final data = jsonDecode(raw);
      if (data is! Json) throw Problem.invalid;
      if (response.statusCode < 200 || response.statusCode >= 300) {
        final error = data['error'];
        if (error is! Json ||
            error['code'] is! String ||
            error['message'] is! String) {
          throw Problem.invalid;
        }
        throw Problem(
          error['code'],
          error['message'],
          status: response.statusCode,
          details: error['details'] as Json?,
          retryAfter: int.tryParse(response.headers.value('retry-after') ?? ''),
        );
      }
      return data;
    } on Problem {
      rethrow;
    } on FormatException {
      throw Problem.invalid;
    } on HandshakeException {
      throw const Problem('tls', 'Не удалось проверить сертификат сервера.');
    } on IOException {
      throw Problem.offline;
    } on TimeoutException {
      throw Problem.offline;
    }
  }

  @override
  Future<SignalLink> connect(String token) async {
    final uri = server.replace(scheme: 'wss', path: '/api/v1/ws');
    final pending = WebSocket.connect(
      uri.toString(),
      headers: {HttpHeaders.authorizationHeader: 'Bearer $token'},
      customClient: _client,
    );
    try {
      final socket = await pending.timeout(networkTimeout);
      socket.pingInterval = const Duration(seconds: 15);
      return SignalLink(
        socket.map((raw) {
          final data = jsonDecode(raw as String);
          if (data is! Json) throw Problem.invalid;
          return data;
        }),
        () async {
          await socket.close();
        },
      );
    } on TimeoutException {
      unawaited(
        pending.then<void>((socket) => socket.close(), onError: (_) {}),
      );
      throw Problem.offline;
    } on IOException {
      throw Problem.offline;
    }
  }

  @override
  void close() => _client.close(force: true);
}

/// Срок отсчитывается от часов БД по монотонному времени этого процесса.
class Deadline {
  Deadline(String end, String now)
    : _initial = DateTime.parse(end).difference(DateTime.parse(now));
  Deadline.after(this._initial);
  final Duration _initial;
  final Stopwatch _watch = Stopwatch()..start();
  Duration get remaining => _initial - _watch.elapsed;
  int get seconds => remaining.inMicroseconds <= 0
      ? 0
      : (remaining.inMicroseconds / Duration.microsecondsPerSecond).ceil();
  bool get expired => remaining <= Duration.zero;
}
