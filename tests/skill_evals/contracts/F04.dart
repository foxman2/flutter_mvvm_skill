import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:{{project_name}}/app.dart';
import 'package:{{project_name}}/app_container.dart';

void main() {
  testWidgets('global theme uses the agreed seed', (tester) async {
    await AppContainer.setup();
    await tester.pumpWidget(const App());
    final app = tester.widget<MaterialApp>(find.byType(MaterialApp));
    expect(
      app.theme!.colorScheme,
      ColorScheme.fromSeed(seedColor: Colors.teal),
    );
  });
}
