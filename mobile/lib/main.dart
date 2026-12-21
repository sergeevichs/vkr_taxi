import 'dart:async';

import 'package:material_ui/material_ui.dart';

import 'api.dart';
import 'home.dart';
import 'login.dart';
import 'rides.dart';
import 'session.dart';
import 'theme.dart';

void main() {
  WidgetsFlutterBinding.ensureInitialized();
  try {
    final server = Uri.parse(
      const String.fromEnvironment(
        'API_URL',
        defaultValue: 'https://10.0.2.2:8443',
      ),
    );
    final api = TaxiApi(server, ca: const String.fromEnvironment('CA_BASE64'));
    runApp(TaxiApp(api: api, vault: SecureVault(server.origin)));
  } catch (_) {
    runApp(
      MaterialApp(
        theme: taxiTheme(),
        home: const Scaffold(
          body: SafeArea(
            child: Center(
              child: Notice(
                'Проверьте HTTPS-адрес и сертификат стенда в настройках сборки.',
                color: TaxiColors.red,
              ),
            ),
          ),
        ),
      ),
    );
  }
}

class TaxiApp extends StatefulWidget {
  const TaxiApp({required this.api, required this.vault, super.key});
  final Gateway api;
  final Vault vault;

  @override
  State<TaxiApp> createState() => _TaxiAppState();
}

class _TaxiAppState extends State<TaxiApp> {
  late final AccountSession session;
  late final Rides rides;
  late final AppLifecycleListener lifecycle;
  bool restoring = true;
  bool foreground = true;
  Problem? reason;
  Problem? restoreError;

  @override
  void initState() {
    super.initState();
    session = AccountSession(widget.api, widget.vault, onEnd: _logout);
    rides = Rides(session);
    lifecycle = AppLifecycleListener(
      onPause: () {
        foreground = false;
        rides.pause();
        setState(() {});
      },
      onResume: () {
        if (foreground) return;
        foreground = true;
        unawaited(rides.start());
      },
    );
    _restore();
  }

  Future<void> _restore() async {
    setState(() {
      restoreError = null;
      restoring = true;
    });
    try {
      final ok = await session.restore();
      if (ok && mounted) _entered();
    } on Problem catch (e) {
      if (mounted && restoring) restoreError = e;
    } finally {
      if (mounted) {
        setState(() {
          restoring = false;
        });
      }
    }
  }

  void _entered() {
    setState(() {
      reason = null;
    });
    if (foreground) unawaited(rides.start());
  }

  void _logout(Problem? problem) {
    if (!mounted) return;
    rides.reset();
    setState(() {
      restoring = false;
      restoreError = null;
      reason = problem;
    });
  }

  @override
  void dispose() {
    lifecycle.dispose();
    rides.dispose();
    widget.api.close();
    super.dispose();
  }

  @override
  Widget build(BuildContext context) {
    final Widget page;
    if (restoring) {
      page = const Scaffold(
        body: Center(
          child: CircularProgressIndicator(
            semanticsLabel: 'Восстанавливаем вход',
          ),
        ),
      );
    } else if (restoreError != null) {
      page = Scaffold(
        body: SafeArea(
          child: Center(
            child: SingleChildScrollView(
              padding: const EdgeInsets.all(16),
              child: Panel([
                Failure(restoreError!, _restore),
                gap12,
                TextButton(
                  onPressed: () async {
                    try {
                      await session.clear();
                    } on Problem catch (e) {
                      if (mounted) {
                        setState(() {
                          reason = e;
                        });
                      }
                    }
                  },
                  child: const Text('Сменить аккаунт'),
                ),
              ]),
            ),
          ),
        ),
      );
    } else if (session.signedIn) {
      page = Home(rides);
    } else {
      page = Login(session, _entered, reason: reason);
    }
    return MaterialApp(
      // Удалить и открытые маршруты, и все диалоги прежнего владельца.
      key: ValueKey(session.userId),
      theme: taxiTheme(),
      locale: const Locale('ru'),
      localizationsDelegates: GlobalMaterialLocalizations.delegates,
      supportedLocales: const [Locale('ru')],
      title: 'Такси в Касимове',
      debugShowCheckedModeBanner: false,
      home: page,
    );
  }
}
