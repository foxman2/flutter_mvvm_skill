import 'package:flutter_test/flutter_test.dart';
import 'package:{{project_name}}/pages/input_alert/input_alert_view_model.dart';

void main() {
  test('initial text and edits submit the same trimmed value', () async {
    for (final edited in [false, true]) {
      final results = <Object?>[];
      final vm = InputAlertViewModel(
        initialValue: '  Mei  Lin  ',
        onSubmitted: (value) async => results.add(value),
      );
      addTearDown(vm.dispose);
      vm.popPage = ([value]) => results.add(value);
      vm.initState();
      expect(vm.initialValue, '  Mei  Lin  ');
      if (edited) vm.onInputText(vm.initialValue);
      await vm.onClickOk();
      expect(results, ['Mei  Lin', 'Mei  Lin']);
    }
  });

  test('blank values still follow allowEmpty', () {
    for (final allow in [false, true]) {
      final vm = InputAlertViewModel(initialValue: '   ', allowEmpty: allow);
      addTearDown(vm.dispose);
      vm.initState();
      expect(vm.isDoneEnabled.value, allow);
    }
  });
}
