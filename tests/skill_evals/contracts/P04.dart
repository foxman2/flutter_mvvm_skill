import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:{{project_name}}/app.dart';
import 'package:{{project_name}}/app_container.dart';

void main() {
  testWidgets('only the home list has the requested padding', (tester) async {
    await AppContainer.setup();
    await tester.pumpWidget(const App());
    final list = tester.widget<ListView>(find.byType(ListView));
    expect(list.padding, const EdgeInsets.all(16));
  });
}
