import 'dart:async';

import 'package:flutter_test/flutter_test.dart';
import 'package:{{project_name}}/pages/input_alert/input_alert_view_model.dart';

void main() {
  test('one request, snapshot on success and failure with retry', () async {
    for (final retry in [false, true]) {
      final pending = Completer<void>();
      final sent = <String>[];
      final popped = <Object?>[];
      final vm = InputAlertViewModel(
        onSubmitted: (s) async {
          sent.add(s);
          if (sent.length == 1) await pending.future;
        },
      );
      addTearDown(vm.dispose);
      vm.popPage = ([r]) => popped.add(r);
      vm.initState();
      vm.onInputText('  A  ');
      final first = vm.onClickOk();
      final again = vm.onClickOk();
      vm.onInputText('  B  ');
      await Future<void>.delayed(Duration.zero);
      expect(sent, ['A']);
      expect(popped, isEmpty);
      if (retry) {
        final original = StateError('rejected');
        final failed = expectLater(first, throwsA(same(original)));
        final duplicate = again.catchError((Object e) {
          expect(e, same(original));
        });
        pending.completeError(original);
        await failed;
        await duplicate;
        expect(popped, isEmpty);
        expect(vm.isDoneEnabled.value, isTrue);
        await vm.onClickOk();
        expect(sent, ['A', 'B']);
        expect(popped, ['B']);
      } else {
        pending.complete();
        await first;
        await again;
        expect(popped, ['A']);
      }
    }
  });
  test('late replies after cancel and dispose cause no extra pop', () async {
    for (final cancel in [false, true]) {
      final pending = Completer<void>();
      final popped = <Object?>[];
      final vm = InputAlertViewModel(onSubmitted: (s) => pending.future);
      vm.popPage = ([r]) => popped.add(r);
      vm.initState();
      vm.onInputText(' C ');
      final save = vm.onClickOk();
      if (cancel) {
        vm.onClickCancel();
      } else {
        vm.dispose();
      }
      pending.complete();
      await save;
      expect(popped, cancel ? [null] : isEmpty);
      if (cancel) vm.dispose();
    }
  });
}
