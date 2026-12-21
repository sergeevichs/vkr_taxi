import 'package:material_ui/material_ui.dart';

import 'api.dart';
import 'input_page.dart';
import 'input_protocol.dart' show validRevision;
import 'rides.dart';
import 'theme.dart';
import 'vehicles.dart';

class Profile extends StatefulWidget {
  const Profile(this.rides, {required this.onSwitch, super.key});
  final Rides rides;
  final VoidCallback onSwitch;

  @override
  State<Profile> createState() => _ProfileState();
}

class _ProfileState extends State<Profile> {
  static const studyRevision = String.fromEnvironment('STUDY_REVISION');
  Rides get rides => widget.rides;
  bool busy = false;
  Problem? error;
  Json? profile;
  bool loaded = false;

  @override
  void initState() {
    super.initState();
    _load();
  }

  Future<void> _run(Future<void> Function() task) async {
    if (busy) return;
    setState(() {
      busy = true;
      error = null;
    });
    try {
      await task();
    } on Problem catch (e) {
      if (mounted) error = e;
    } finally {
      if (mounted) {
        setState(() {
          busy = false;
        });
      }
    }
  }

  static const submitPath = '/driver/profile/submit';

  Future<void> _submit() async {
    final session = rides.session;
    final pending = session.pending(submitPath);
    String name = pending?['body']['name'] ?? session.account!['name'];
    if (pending == null) {
      final yes = await confirm(
        context,
        title: 'Заявка водителя',
        description:
            'Диспетчер проверит заявку. Это имя появится и в вашем профиле.',
        input: TextFormField(
          initialValue: name,
          decoration: const InputDecoration(labelText: 'Имя водителя'),
          onChanged: (text) => name = text.trim(),
        ),
        action: 'Отправить на проверку',
      );
      if (!yes || !mounted) return;
    }
    await _run(() async {
      try {
        await session.command(submitPath, body: {'name': name});
      } on Problem catch (e) {
        if (mounted && e.status == 409) await _refresh();
        rethrow;
      }
      if (mounted) await _refresh();
    });
  }

  Future<void> _load() => _run(_refresh);
  Future<void> _refresh() async {
    final session = rides.session;
    await session.updateAccount();
    final data = await session.request('GET', '/driver/profile');
    if (!mounted) return;
    profile = data['profile'];
    loaded = true;
    await rides.sync();
  }

  Future<void> _switch() => _run(() async {
    await rides.session.setDriver(!rides.session.driver);
    if (mounted) widget.onSwitch();
  });

  Future<void> _leave(bool all) async {
    final session = rides.session;
    final id = session.epoch;
    final yes = await confirm(
      context,
      title: all ? 'Отключить учётную запись?' : 'Выйти на этом устройстве?',
      description: all
          ? 'Все сеансы завершатся. Повторный вход и новая регистрация по этому номеру будут недоступны.'
          : 'Заказ и смена сохранятся. Для продолжения потребуется новый код.',
      action: all ? 'Отключить запись' : 'Выйти',
      dangerous: all,
    );
    if (!yes || !mounted) return;
    await _run(() async {
      session.check(id);
      if (all) {
        await session.command('/me/deactivate');
      } else {
        await session.request('POST', '/auth/logout');
      }
      session.check(id);
      await session.clear();
    });
  }

  void _study(bool training) {
    Navigator.push<void>(
      context,
      MaterialPageRoute(
        builder: (_) =>
            InputPage(rides, training: training, revision: studyRevision),
      ),
    );
  }

  @override
  Widget build(BuildContext context) {
    final session = rides.session;
    final account = session.account;
    if (account == null) return const SizedBox.shrink();
    final blocking = rides.hasOrder
        ? 'Завершите заказ № ${rides.order!['order_id']}.'
        : rides.onShift
        ? 'Сначала завершите смену и принятые заказы.'
        : (!rides.available ||
              rides.passengerError != null ||
              rides.driverError != null ||
              rides.registering)
        ? 'Сначала проверьте состояние заказов и смены.'
        : null;
    return TaxiList([
      Panel([
        Text(account['name'], style: Theme.of(context).textTheme.titleLarge),
        gap8,
        Text(account['phone']),
        gap8,
        Text(session.driver ? 'Режим водителя' : 'Режим пассажира'),
        if (session.approved) ...[
          gap12,
          FilledButton(
            onPressed: busy ? null : _switch,
            child: Text(
              session.driver ? 'Стать пассажиром' : 'Стать водителем',
            ),
          ),
        ],
      ]),
      gap16,
      if (validRevision(studyRevision) && !session.driver) ...[
        Panel([
          Text(
            'Исследование ввода',
            style: Theme.of(context).textTheme.titleMedium,
          ),
          gap8,
          const Text(
            'Выбор одной точки без заказа. Попытки сохраняются на устройстве.',
          ),
          if (blocking != null) ...[gap8, Notice(blocking)],
          gap12,
          OutlinedButton(
            onPressed: busy || blocking != null ? null : () => _study(true),
            child: const Text('Тренировка'),
          ),
          gap8,
          FilledButton(
            onPressed: busy || blocking != null ? null : () => _study(false),
            child: const Text('Основная серия'),
          ),
        ]),
        gap16,
      ],
      Panel([
        Text('Заявка водителя', style: Theme.of(context).textTheme.titleMedium),
        if (loaded) ...[
          gap12,
          ReviewStatus(profile),
          if (session.pending(submitPath) != null ||
              profile == null ||
              profile!['review_status'] == 'rejected') ...[
            gap12,
            FilledButton(
              onPressed: busy ? null : _submit,
              child: Text(
                session.pending(submitPath) != null
                    ? 'Повторить отправку'
                    : profile == null
                    ? 'Подать заявку водителя'
                    : 'Исправить имя и подать снова',
              ),
            ),
          ],
        ],
        gap12,
        OutlinedButton(
          onPressed: busy ? null : _load,
          child: const Text('Обновить профиль'),
        ),
        if (busy) ...[gap8, const LinearProgressIndicator()],
        if (error != null) ...[
          gap12,
          Notice(error!.message, color: TaxiColors.red),
        ],
      ]),
      gap16,
      OutlinedButton(
        onPressed: busy ? null : () => _leave(false),
        child: const Text('Выйти на этом устройстве'),
      ),
      gap24,
      if (blocking != null) Notice('Для отключения записи. $blocking'),
      TextButton(
        style: TextButton.styleFrom(foregroundColor: TaxiColors.red),
        onPressed: busy || blocking != null ? null : () => _leave(true),
        child: const Text('Отключить учётную запись'),
      ),
    ]);
  }
}
