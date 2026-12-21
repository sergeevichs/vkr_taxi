import 'dart:ui' as ui;

import 'package:flutter/foundation.dart';
import 'package:flutter_map/flutter_map.dart';
import 'package:kasimov_taxi/api.dart';
import 'package:kasimov_taxi/theme.dart';
import 'package:kasimov_taxi/voice.dart';
import 'package:material_ui/material_ui.dart';

class FakeVoice implements VoiceInput {
  final results = <void Function(String)>[];
  final endings = <void Function(Problem?)>[];
  int cancelled = 0;
  @override
  Future<void> start({
    required void Function(String) text,
    required void Function(Problem?) done,
  }) async {
    results.add(text);
    endings.add(done);
  }

  @override
  Future<void> cancel() async {
    cancelled++;
  }
}

// Тестируем событие декодирования плитки, без внешнего трафика.
class _Image extends ImageProvider<_Image> {
  const _Image(this.fail, this.blank);
  final bool fail;
  final bool blank;
  @override
  Future<_Image> obtainKey(ImageConfiguration configuration) =>
      SynchronousFuture(this);
  @override
  ImageStreamCompleter loadImage(_Image key, ImageDecoderCallback decode) {
    if (fail) {
      return OneFrameImageStreamCompleter(Future.error(Problem.offline));
    }
    final recorder = ui.PictureRecorder();
    final canvas = ui.Canvas(recorder);
    if (!blank) canvas.drawColor(TaxiColors.line, ui.BlendMode.src);
    final picture = recorder.endRecording();
    final side = blank ? 1 : 256;
    final image = picture.toImageSync(side, side);
    picture.dispose();
    return OneFrameImageStreamCompleter(
      SynchronousFuture(ImageInfo(image: image)),
    );
  }
}

class FakeTiles extends TileProvider {
  FakeTiles(this.fail, {this.firstBlank = false});
  final bool fail;
  bool firstBlank;
  final zooms = <int>{};
  @override
  ImageProvider getImage(TileCoordinates coordinates, TileLayer options) {
    zooms.add(coordinates.z);
    final image = _Image(fail, firstBlank);
    firstBlank = false;
    return image;
  }
}
