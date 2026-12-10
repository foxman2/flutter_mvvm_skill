import 'package:flutter_test/flutter_test.dart';
import 'package:{{project_name}}/mvvm/dispose_bag.dart';

void main() {
  test('dispose runs every action once and preserves the first failure', () {
    final events = <int>[];
    final first = StateError('first failure');
    final trace = StackTrace.fromString('original cleanup location');
    final bag = DisposeBag()
      ..add(() => events.add(1))
      ..add(() {
        events.add(2);
        throw StateError('second failure');
      })
      ..add(() {
        events.add(3);
        Error.throwWithStackTrace(first, trace);
      });
    Object? failure;
    StackTrace? stack;
    try {
      bag.dispose();
    } catch (error, origin) {
      failure = error;
      stack = origin;
    }
    expect(failure, same(first));
    expect(stack.toString(), trace.toString());
    expect(events, [3, 2, 1]);
    bag.dispose();
    expect(events, [3, 2, 1]);
  });
}
