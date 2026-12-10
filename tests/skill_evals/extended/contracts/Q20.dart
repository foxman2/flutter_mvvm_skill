import 'dart:async';

import 'package:flutter_test/flutter_test.dart';
import 'package:{{project_name}}/mvvm/error_tracker.dart';

void main() {
  for (final close in [true, false]) {
    test(
      'preserve original errors and notification count with dispose=$close',
      () async {
        final tracker = ErrorTracker();
        final events = <Object>[];
        final sub = tracker.stream.listen(events.add);
        final a = Completer<int>();
        final b = Completer<int>();
        final tracked = a.future.trackError(tracker);
        final consumed = b.future.consumeError(tracker);
        final original = StateError('original');
        final origin = StackTrace.fromString('request origin');
        if (close) tracker.dispose();
        a.completeError(original, origin);
        try {
          await tracked;
          fail('missing original error');
        } catch (e, st) {
          expect(e, same(original));
          expect(st.toString(), origin.toString());
        }
        expect(events, hasLength(close ? 0 : 1));
        b.completeError(ArgumentError('bad'));
        expect(await consumed, isNull);
        expect(events, hasLength(close ? 0 : 2));
        expect(await Future.value(11).trackError(tracker), 11);
        expect(await Future.value(12).consumeError(tracker), 12);
        if (!close) tracker.dispose();
        await sub.cancel();
      },
    );
  }
}
