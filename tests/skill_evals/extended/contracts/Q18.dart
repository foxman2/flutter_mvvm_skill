import 'dart:async';

import 'package:flutter_test/flutter_test.dart';
import 'package:{{project_name}}/mvvm/loading_tracker.dart';

void main() {
  test('busy transitions only at zero crossings', () async {
    final tracker = LoadingTracker();
    final events = <bool>[];
    final sub = tracker.isLoading.listen(events.add);
    await Future<void>.delayed(Duration.zero);
    final a = Completer<int>();
    final b = Completer<int>();
    final x = a.future.trackLoading(tracker);
    final y = b.future.trackLoading(tracker);
    b.complete(5);
    expect(await y, 5);
    await Future<void>.delayed(Duration.zero);
    expect(events, [false, true]);
    a.complete(4);
    expect(await x, 4);
    tracker.decrement();
    await Future<void>.delayed(Duration.zero);
    expect(events, [false, true, false]);
    await sub.cancel();
    tracker.dispose();
  });

  test(
    'late completion preserves result, failure and stack in both orders',
    () async {
      for (final failFirst in [true, false]) {
        final t = LoadingTracker();
        final a = Completer<int>();
        final b = Completer<int>();
        final value = a.future.trackLoading(t);
        final failed = b.future.trackLoading(t);
        final original = StateError('original');
        final origin = StackTrace.fromString('request origin');
        final checked = failed.then<void>(
          (_) => fail('lost error'),
          onError: (Object e, StackTrace st) {
            expect(e, same(original));
            expect(st.toString(), origin.toString());
          },
        );
        t.dispose();
        if (failFirst) {
          b.completeError(original, origin);
          await checked;
        }
        a.complete(137);
        expect(await value, 137);
        if (!failFirst) {
          b.completeError(original, origin);
          await checked;
        }
      }
    },
  );
}
