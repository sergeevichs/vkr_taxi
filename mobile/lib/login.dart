import 'dart:async';

import 'package:material_ui/material_ui.dart';

import 'api.dart';
import 'session.dart';
import 'theme.dart';

class Login extends StatefulWidget {
  const Login(this.session, this.onLogin, {this.reason, super.key});
  final AccountSession session;
  final VoidCallback onLogin;
  final Problem? reason;

  @override
  State<Login> createState() => _LoginState();
}

class _LoginState extends State<Login> {
  final phone = TextEditingController();
  final code = TextEditingController();
  final name = TextEditingController();
  int? challenge;
  Deadline? expires;
  Deadline? resend;
  bool needsName = false;
  bool busy = false;
  late Problem? error = widget.reason;
  Timer? ticker;

  @override
  void dispose() {
    ticker?.cancel();
    phone.dispose();
    code.dispose();
    name.dispose();
    super.dispose();
  }

  void _edit() {
    ticker?.cancel();
    setState(() {
      _clearCode();
      resend = null;
      error = null;
    });
  }

  void _clearCode() {
    challenge = null;
    expires = null;
    code.clear();
    name.clear();
    needsName = false;
  }

  void _tick() {
    ticker?.cancel();
    ticker = Timer.periodic(const Duration(seconds: 1), (timer) {
      if ((expires?.expired ?? true) && (resend?.expired ?? true)) {
        timer.cancel();
      }
      setState(() {});
    });
  }

  Future<void> _submit({bool request = false}) async {
    if (busy) return;
    if (request && resend?.expired == false) return;
    if (!request && (expires?.expired ?? true)) return;
    FocusManager.instance.primaryFocus?.unfocus();
    setState(() {
      busy = true;
      error = null;
    });
    try {
      if (request) {
        final data = await widget.session.api.send(
          'POST',
          '/auth/otp/request',
          body: {'phone': phone.text.trim()},
        );
        if (!mounted) return;
        _clearCode();
        challenge = data['challenge_id'];
        expires = Deadline(data['expires_at'], data['server_time']);
        resend = Deadline(data['resend_at'], data['server_time']);
        _tick();
      } else {
        await widget.session.verify(
          challenge!,
          code.text.trim(),
          needsName ? name.text.trim() : null,
        );
        if (mounted) widget.onLogin();
      }
    } on Problem catch (e) {
      if (!mounted) return;
      if (e.code == 'name_required') {
        needsName = true;
      } else {
        if (e.retryAfter != null) {
          resend = Deadline.after(Duration(seconds: e.retryAfter!));
          _tick();
        }
        error = e;
      }
    } finally {
      if (mounted) {
        setState(() {
          busy = false;
        });
      }
    }
  }

  @override
  Widget build(BuildContext context) {
    final waiting = resend?.expired == false;
    final expired = expires?.expired == true;
    final retryLabel = waiting
        ? 'Повтор через ${resend!.seconds} с'
        : 'Запросить ещё раз';
    return Scaffold(
      body: SafeArea(
        child: Center(
          child: SingleChildScrollView(
            padding: const EdgeInsets.all(16),
            child: ConstrainedBox(
              constraints: const BoxConstraints(maxWidth: 440),
              child: Column(
                crossAxisAlignment: CrossAxisAlignment.stretch,
                children: [
                  const Align(
                    alignment: Alignment.centerLeft,
                    child: CircleAvatar(
                      radius: 30,
                      backgroundColor: TaxiColors.blue,
                      foregroundColor: Colors.white,
                      child: Icon(Icons.local_taxi_outlined, size: 32),
                    ),
                  ),
                  gap16,
                  Text(
                    'Такси в Касимове',
                    style: Theme.of(context).textTheme.headlineSmall,
                  ),
                  gap8,
                  const Text('Тестовый режим · учебный стенд'),
                  gap24,
                  Panel([
                    if (challenge == null) ...[
                      Text(
                        'Вход по телефону',
                        style: Theme.of(context).textTheme.titleMedium,
                      ),
                      gap12,
                      TextField(
                        controller: phone,
                        enabled: !busy,
                        keyboardType: TextInputType.phone,
                        decoration: const InputDecoration(
                          labelText: 'Номер телефона',
                          helperText: 'Только тестовые номера стенда',
                          helperMaxLines: 2,
                        ),
                        onChanged: (_) {
                          if (waiting) _edit();
                        },
                        onSubmitted: (_) => _submit(request: true),
                      ),
                      gap16,
                      FilledButton(
                        onPressed: busy || waiting
                            ? null
                            : () => _submit(request: true),
                        child: Text(waiting ? retryLabel : 'Получить код'),
                      ),
                    ] else ...[
                      Text(
                        phone.text.trim(),
                        style: Theme.of(context).textTheme.titleMedium,
                      ),
                      Align(
                        alignment: Alignment.centerLeft,
                        child: TextButton(
                          onPressed: busy ? null : _edit,
                          child: const Text('Изменить номер'),
                        ),
                      ),
                      Text(
                        'Запрос № $challenge. Получите код у организатора показа.',
                      ),
                      gap12,
                      TextField(
                        controller: code,
                        enabled: !busy && !expired,
                        keyboardType: TextInputType.number,
                        obscureText: true,
                        enableSuggestions: false,
                        autocorrect: false,
                        decoration: const InputDecoration(
                          labelText: 'Код входа',
                        ),
                        onSubmitted: (_) => _submit(),
                      ),
                      gap8,
                      Text(
                        expired
                            ? 'Срок кода истёк'
                            : 'Код действует ещё ${expires!.seconds} с',
                      ),
                      if (needsName) ...[
                        gap12,
                        const Text('Для первого входа укажите имя.'),
                        gap8,
                        TextField(
                          controller: name,
                          enabled: !busy && !expired,
                          textCapitalization: TextCapitalization.words,
                          decoration: const InputDecoration(
                            labelText: 'Ваше имя',
                          ),
                          onSubmitted: (_) => _submit(),
                        ),
                      ],
                      gap16,
                      FilledButton(
                        onPressed: busy || expired ? null : _submit,
                        child: const Text('Войти'),
                      ),
                      gap8,
                      TextButton(
                        onPressed: busy || waiting
                            ? null
                            : () => _submit(request: true),
                        child: Text(retryLabel),
                      ),
                    ],
                    if (busy) ...[gap12, const LinearProgressIndicator()],
                    if (error != null) ...[
                      gap12,
                      Notice(error!.message, color: TaxiColors.red),
                    ],
                  ]),
                ],
              ),
            ),
          ),
        ),
      ),
    );
  }
}
