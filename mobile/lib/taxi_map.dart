import 'dart:async';

import 'package:flutter_map/flutter_map.dart';
import 'package:latlong2/latlong.dart';
import 'package:material_ui/material_ui.dart';

import 'api.dart';
import 'theme.dart';

LatLng _point(List pair) =>
    LatLng((pair[1] as num).toDouble(), (pair[0] as num).toDouble());

class TaxiMap extends StatelessWidget {
  const TaxiMap({
    this.pickup,
    this.dropoff,
    this.geometry,
    this.confirmation,
    this.onLoadError,
    this.tiles,
    super.key,
  }) : assert(pickup != null || dropoff != null);
  final Json? pickup;
  final Json? dropoff;
  final Json? geometry;
  final Widget Function(bool ready)? confirmation;
  final VoidCallback? onLoadError;
  final TileProvider Function()? tiles;

  @override
  Widget build(BuildContext context) {
    final points = <String, LatLng>{
      if (pickup != null) 'А': _point(pickup!['point']['coordinates']),
      if (dropoff != null) 'Б': _point(dropoff!['point']['coordinates']),
    };
    final route = [
      for (final pair in geometry?['coordinates'] ?? []) _point(pair),
    ];
    return LayoutBuilder(
      builder: (context, area) {
        final size = Size(area.maxWidth, confirmation == null ? 204 : 272);
        return _MapFrame(
          key: ValueKey((size, points['А'], points['Б'], route.length)),
          size: size,
          points: points,
          route: route,
          tiles: tiles,
          confirmation: confirmation,
          onLoadError: onLoadError,
        );
      },
    );
  }
}

class _MapFrame extends StatefulWidget {
  const _MapFrame({
    required this.size,
    required this.points,
    required this.route,
    this.tiles,
    this.confirmation,
    this.onLoadError,
    super.key,
  });
  final Size size;
  final Map<String, LatLng> points;
  final List<LatLng> route;
  final Widget Function(bool ready)? confirmation;
  final VoidCallback? onLoadError;
  final TileProvider Function()? tiles;

  @override
  State<_MapFrame> createState() => _MapFrameState();
}

class _MapFrameState extends State<_MapFrame> {
  static const tileDimension = 256;

  // Подгоняем маршрут до загрузки. Иначе в проверку попадут плитки
  // предыдущего масштаба, которые карта уже перестала загружать.
  late final MapCamera camera =
      CameraFit.coordinates(
        coordinates: [...widget.points.values, ...widget.route],
        padding: const EdgeInsets.all(32),
        maxZoom: 17,
      ).fit(
        MapCamera.initialCamera(const MapOptions())
            .withNonRotatedSize(widget.size),
      );
  int generation = 0;
  bool ready = false;
  bool failed = false;
  final visible = <TileImage>{};
  Timer? timeout;
  late TileProvider provider;

  @override
  void initState() {
    super.initState();
    _load();
  }

  void _load() {
    ++generation;
    visible.clear();
    ready = failed = false;
    provider =
        widget.tiles?.call() ??
        NetworkTileProvider(
          attemptDecodeOfHttpErrorResponses: false,
          silenceExceptions: true,
        );
    timeout?.cancel();
    timeout = Timer(networkTimeout, () {
      if (mounted && !ready) {
        widget.onLoadError?.call();
        setState(() {
          failed = true;
        });
      }
    });
  }

  @override
  void dispose() {
    timeout?.cancel();
    super.dispose();
  }

  Widget _tile(BuildContext context, Widget child, TileImage image) {
    visible.add(image);
    final version = generation;
    WidgetsBinding.instance.addPostFrameCallback((_) {
      if (!mounted || version != generation) return;
      // При отмене запроса или сетевой ошибке flutter_map может вернуть
      // прозрачную заглушку 1 × 1. Для проверки адреса нужны все плитки OSM.
      final error = visible.any((tile) {
        final raster = tile.imageInfo?.image;
        return tile.loadError ||
            raster != null &&
                (raster.width != tileDimension ||
                    raster.height != tileDimension);
      });
      final complete =
          !error && visible.every((tile) => tile.loadFinishedAt != null);
      if (!error && !complete) return;
      timeout?.cancel();
      if (failed != error || ready != complete) {
        if (error && !failed) widget.onLoadError?.call();
        setState(() {
          failed = error;
          ready = complete;
        });
      }
    });
    return child;
  }

  @override
  Widget build(BuildContext context) {
    final single = widget.points.length == 1;
    return Column(
      crossAxisAlignment: CrossAxisAlignment.stretch,
      children: [
        Semantics(
          label: single
              ? 'Точка ${widget.points.keys.single} на карте'
              : 'Карта поездки от А до Б',
          image: true,
          child: ClipRRect(
            borderRadius: BorderRadius.circular(14),
            child: SizedBox(
              height: widget.size.height,
              child: Stack(
                fit: StackFit.expand,
                children: [
                  FlutterMap(
                    key: ValueKey(generation),
                    options: MapOptions(
                      interactionOptions: const InteractionOptions(
                        flags: InteractiveFlag.none,
                      ),
                      initialCenter: single
                          ? widget.points.values.single
                          : camera.center,
                      initialZoom: single ? 17 : camera.zoom,
                    ),
                    children: [
                      TileLayer(
                        urlTemplate:
                            'https://tile.openstreetmap.org/{z}/{x}/{y}.png',
                        userAgentPackageName: 'ru.kasimov.kasimov_taxi',
                        tileProvider: provider,
                        tileDimension: tileDimension,
                        panBuffer: 0,
                        keepBuffer: 0,
                        tileDisplay: const TileDisplay.instantaneous(),
                        evictErrorTileStrategy: EvictErrorTileStrategy.dispose,
                        tileBuilder: _tile,
                      ),
                      if (widget.route.isNotEmpty)
                        PolylineLayer(
                          polylines: [
                            Polyline(
                              points: widget.route,
                              strokeWidth: 5,
                              color: TaxiColors.blue,
                              borderColor: Colors.white,
                              borderStrokeWidth: 2,
                            ),
                          ],
                        ),
                      MarkerLayer(
                        markers: [
                          for (final spot in widget.points.entries)
                            Marker(
                              point: spot.value,
                              width: 34,
                              height: 34,
                              child: DecoratedBox(
                                decoration: BoxDecoration(
                                  shape: BoxShape.circle,
                                  color: spot.key == 'А'
                                      ? TaxiColors.blue
                                      : TaxiColors.green,
                                  border: Border.all(
                                    width: 3,
                                    color: Colors.white,
                                  ),
                                  boxShadow: const [
                                    BoxShadow(
                                      color: Colors.black26,
                                      blurRadius: 6,
                                    ),
                                  ],
                                ),
                                child: Center(
                                  child: Text(
                                    spot.key,
                                    textScaler: TextScaler.noScaling,
                                    style: const TextStyle(
                                      color: Colors.white,
                                      fontWeight: FontWeight.bold,
                                    ),
                                  ),
                                ),
                              ),
                            ),
                        ],
                      ),
                    ],
                  ),
                  if (!failed && !ready)
                    const Align(
                      alignment: Alignment.topCenter,
                      child: LinearProgressIndicator(
                        semanticsLabel: 'Загружаем карту',
                      ),
                    ),
                ],
              ),
            ),
          ),
        ),
        gap8,
        Text(
          '© Участники OpenStreetMap',
          textAlign: TextAlign.end,
          style: Theme.of(context).textTheme.bodySmall,
        ),
        if (failed) ...[
          gap8,
          Notice(
            widget.confirmation != null
                ? 'Карта недоступна. Для подтверждения нужно проверить точку.'
                : 'Карта недоступна. Адреса и действия сохранены.',
          ),
          TextButton(
            onPressed: () => setState(_load),
            child: const Text('Загрузить карту ещё раз'),
          ),
        ],
        if (widget.confirmation != null) widget.confirmation!(ready),
      ],
    );
  }
}
