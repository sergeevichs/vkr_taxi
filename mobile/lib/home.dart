import 'dart:async';

import 'package:material_ui/material_ui.dart';

import 'passenger.dart';
import 'position.dart';
import 'profile.dart';
import 'rides.dart';
import 'shift.dart';
import 'theme.dart';
import 'vehicles.dart';

class Home extends StatefulWidget {
  const Home(this.rides, {this.location = const PhoneLocation(), super.key});
  final Rides rides;
  final PhoneLocation location;

  @override
  State<Home> createState() => _HomeState();
}

class _HomeState extends State<Home> {
  int tab = 0;
  Rides get rides => widget.rides;
  late final PositionSender sender;

  @override
  void initState() {
    super.initState();
    sender = PositionSender(rides, location: widget.location);
  }

  @override
  void dispose() {
    sender.dispose();
    super.dispose();
  }

  void _select(int value) {
    setState(() {
      tab = value;
    });
    if (rides.session.driver && value != 2) unawaited(rides.loadVehicles());
  }

  void _refresh() {
    unawaited(rides.sync());
    if (rides.session.driver) unawaited(rides.loadVehicles());
  }

  Widget _body(bool driver) {
    if (tab == 2) return Profile(rides, onSwitch: () => _select(0));
    if (!driver) {
      return tab == 1
          ? History(rides)
          : PassengerPage(rides, onHistory: () => _select(1));
    }
    return tab == 1
        ? Vehicles(rides)
        : Shift(rides, sender, onVehicles: () => _select(1));
  }

  @override
  Widget build(BuildContext context) => ListenableBuilder(
    listenable: rides,
    builder: (context, _) {
      if (!rides.session.signedIn) return const SizedBox.shrink();
      final driver = rides.session.driver;
      final error = driver ? rides.driverError : rides.passengerError;
      final typing = MediaQuery.viewInsetsOf(context).bottom > 0;
      final compact = typing || MediaQuery.sizeOf(context).height < 480;
      final model =
          modelMovement || rides.shift?['position_source'] == 'simulator';
      const movement = accelerated
          ? 'Модельное движение · ускорено'
          : 'Модельное движение';
      final fallback = !rides.connected && rides.checked && error == null;
      return Scaffold(
        appBar: AppBar(
          title: FittedBox(
            fit: BoxFit.scaleDown,
            child: Column(
              crossAxisAlignment: CrossAxisAlignment.start,
              mainAxisSize: MainAxisSize.min,
              children: [
                Text(driver ? 'Водитель' : 'Пассажир'),
                if (compact && model)
                  const Text(
                    movement,
                    style: TextStyle(fontSize: 14, color: TaxiColors.amber),
                  ),
              ],
            ),
          ),
          actions: [
            if (fallback)
              const Tooltip(
                message: 'Сигналы недоступны. Проверяем состояние каждые 5 с.',
                child: Icon(Icons.sync, color: TaxiColors.amber),
              ),
            IconButton(
              tooltip: 'Обновить состояние',
              onPressed: _refresh,
              icon: const Icon(Icons.refresh),
            ),
          ],
        ),
        body: SafeArea(
          child: Column(
            children: [
              if (!compact && model)
                const Notice(movement, icon: Icons.route_outlined),
              if (!rides.available)
                const LinearProgressIndicator(
                  semanticsLabel: 'Сверяем состояние',
                ),
              Expanded(child: _body(driver)),
            ],
          ),
        ),
        bottomNavigationBar: typing
            ? null
            : NavigationBar(
                height: compact ? 56 : null,
                labelBehavior: compact
                    ? NavigationDestinationLabelBehavior.alwaysHide
                    : null,
                selectedIndex: tab,
                onDestinationSelected: _select,
                destinations: [
                  NavigationDestination(
                    icon: Icon(
                      driver ? Icons.drive_eta_outlined : Icons.route_outlined,
                    ),
                    label: driver ? 'Смена' : 'Поездка',
                  ),
                  if (driver)
                    const NavigationDestination(
                      icon: Icon(Icons.directions_car_outlined),
                      label: 'Автомобили',
                    )
                  else
                    const NavigationDestination(
                      icon: Icon(Icons.history),
                      label: 'История',
                    ),
                  const NavigationDestination(
                    icon: Icon(Icons.person_outline),
                    label: 'Профиль',
                  ),
                ],
              ),
      );
    },
  );
}
