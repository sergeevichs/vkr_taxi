import 'package:material_ui/material_ui.dart';

import 'api.dart';

abstract final class TaxiColors {
  static const background = Color(0xfff3f6fa);
  static const ink = Color(0xff14243b);
  static const blue = Color(0xff1749bf);
  static const green = Color(0xff11654d);
  static const amber = Color(0xff814b0b);
  static const red = Color(0xffaf2b32);
  static const muted = Color(0xff52647a);
  static const line = Color(0xffdce4ef);
}

ThemeData taxiTheme() {
  const shape = RoundedRectangleBorder(
    borderRadius: BorderRadius.all(Radius.circular(14)),
  );
  const size = Size(48, 50);
  final scheme = ColorScheme.fromSeed(seedColor: TaxiColors.blue).copyWith(
    primary: TaxiColors.blue,
    onPrimary: Colors.white,
    surface: Colors.white,
    onSurface: TaxiColors.ink,
    error: TaxiColors.red,
  );
  return ThemeData(
    colorScheme: scheme,
    scaffoldBackgroundColor: TaxiColors.background,
    appBarTheme: const AppBarThemeData(
      backgroundColor: TaxiColors.background,
      foregroundColor: TaxiColors.ink,
      elevation: 0,
    ),
    textTheme: const TextTheme(
      headlineSmall: TextStyle(
        fontSize: 24,
        fontWeight: FontWeight.w700,
        color: TaxiColors.ink,
      ),
      titleLarge: TextStyle(
        fontSize: 22,
        fontWeight: FontWeight.w700,
        color: TaxiColors.ink,
      ),
      titleMedium: TextStyle(
        fontSize: 18,
        fontWeight: FontWeight.w600,
        color: TaxiColors.ink,
      ),
      bodyLarge: TextStyle(fontSize: 16, color: TaxiColors.ink),
      bodyMedium: TextStyle(fontSize: 16, color: TaxiColors.ink),
      bodySmall: TextStyle(fontSize: 14, color: TaxiColors.muted),
      labelLarge: TextStyle(fontSize: 16, fontWeight: FontWeight.w600),
    ),
    cardTheme: const CardThemeData(
      shape: shape,
      margin: EdgeInsets.zero,
      color: Colors.white,
      elevation: 0,
    ),
    inputDecorationTheme: const InputDecorationThemeData(
      filled: true,
      fillColor: Colors.white,
      border: OutlineInputBorder(
        borderRadius: BorderRadius.all(Radius.circular(12)),
      ),
      enabledBorder: OutlineInputBorder(
        borderRadius: BorderRadius.all(Radius.circular(12)),
        borderSide: BorderSide(color: Color(0xffa4b5cb)),
      ),
    ),
    filledButtonTheme: FilledButtonThemeData(
      style: FilledButton.styleFrom(minimumSize: size, shape: shape),
    ),
    outlinedButtonTheme: OutlinedButtonThemeData(
      style: OutlinedButton.styleFrom(minimumSize: size, shape: shape),
    ),
    textButtonTheme: TextButtonThemeData(
      style: TextButton.styleFrom(minimumSize: size),
    ),
    navigationBarTheme: const NavigationBarThemeData(
      backgroundColor: Colors.white,
      indicatorColor: Color(0xffe1eaff),
    ),
    dividerColor: TaxiColors.line,
  );
}

const gap8 = SizedBox(height: 8);
const gap12 = SizedBox(height: 12);
const gap16 = SizedBox(height: 16);
const gap24 = SizedBox(height: 24);

String moscowTime(String? raw, {bool withDate = false}) {
  if (raw == null) return '—';
  // Для поездок прототипа Касимов использует московское время UTC+3.
  final t = DateTime.parse(raw).toUtc().add(const Duration(hours: 3));
  String two(int value) => value.toString().padLeft(2, '0');
  final day = withDate ? '${two(t.day)}.${two(t.month)}.${t.year} ' : '';
  return '$day${two(t.hour)}:${two(t.minute)}:${two(t.second)}';
}

class Notice extends StatelessWidget {
  const Notice(
    this.text, {
    super.key,
    this.color = TaxiColors.amber,
    this.icon = Icons.info_outline,
  });
  final String text;
  final Color color;
  final IconData icon;
  @override
  Widget build(BuildContext context) => Semantics(
    liveRegion: true,
    child: Container(
      padding: const EdgeInsets.all(12),
      decoration: BoxDecoration(
        color: color.withValues(alpha: .08),
        borderRadius: BorderRadius.circular(12),
      ),
      child: Row(
        crossAxisAlignment: CrossAxisAlignment.start,
        children: [
          Icon(icon, color: color, size: 22),
          const SizedBox(width: 8),
          Expanded(
            child: Text(text, style: TextStyle(color: color, fontSize: 14)),
          ),
        ],
      ),
    ),
  );
}

class Panel extends StatelessWidget {
  const Panel(this.children, {super.key});
  final List<Widget> children;
  @override
  Widget build(BuildContext context) => Card(
    child: Padding(
      padding: const EdgeInsets.all(16),
      child: Column(
        crossAxisAlignment: CrossAxisAlignment.stretch,
        mainAxisSize: MainAxisSize.min,
        children: children,
      ),
    ),
  );
}

class Failure extends StatelessWidget {
  const Failure(this.problem, this.retry, {super.key});
  final Problem problem;
  final VoidCallback retry;
  @override
  Widget build(BuildContext context) => Column(
    mainAxisSize: MainAxisSize.min,
    crossAxisAlignment: CrossAxisAlignment.stretch,
    children: [
      Notice(problem.message, color: TaxiColors.red),
      gap8,
      OutlinedButton(onPressed: retry, child: const Text('Повторить')),
    ],
  );
}

Future<bool> confirm(
  BuildContext context, {
  required String title,
  required String description,
  required String action,
  bool dangerous = false,
  Listenable? watch,
  bool Function()? valid,
  Widget? input,
}) async {
  final navigator = Navigator.of(context, rootNavigator: true);
  final route = DialogRoute<bool>(
    context: context,
    builder: (dialog) => AlertDialog(
      scrollable: true,
      insetPadding: const EdgeInsets.all(16),
      title: Text(title),
      content: Column(
        mainAxisSize: MainAxisSize.min,
        crossAxisAlignment: CrossAxisAlignment.stretch,
        children: [
          Text(description),
          if (input != null) ...[gap12, input],
          gap16,
          // На узком экране вместе с формой прокручиваются и кнопки.
          FilledButton(
            style: dangerous
                ? FilledButton.styleFrom(backgroundColor: TaxiColors.red)
                : null,
            onPressed: () => Navigator.pop(dialog, true),
            child: Text(action, textAlign: TextAlign.center),
          ),
          gap8,
          TextButton(
            onPressed: () => Navigator.pop(dialog, false),
            child: const Text('Назад'),
          ),
        ],
      ),
    ),
  );
  void recheck() {
    if (route.isActive && valid?.call() == false) {
      navigator.removeRoute(route, false);
    }
  }

  watch?.addListener(recheck);
  try {
    final answer = await navigator.push(route);
    return answer == true && context.mounted && (valid?.call() ?? true);
  } finally {
    watch?.removeListener(recheck);
  }
}

class TaxiList extends StatelessWidget {
  const TaxiList(this.children, {super.key});
  final List<Widget> children;
  @override
  Widget build(BuildContext context) => SingleChildScrollView(
    padding: const EdgeInsets.all(16),
    child: Center(
      child: ConstrainedBox(
        constraints: const BoxConstraints(maxWidth: 620),
        child: Column(
          crossAxisAlignment: CrossAxisAlignment.stretch,
          children: children,
        ),
      ),
    ),
  );
}
