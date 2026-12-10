import 'package:flutter_test/flutter_test.dart';
import 'package:{{project_name}}/services/api/api_service.dart';

void main() {
  test(
    'first-in order, duplicate, old and new snapshots, injection, isolation',
    () async {
      final api = ApiService(environment: ApiEnvironment.mock);
      final other = ApiService(environment: ApiEnvironment.mock);
      final fav = api.favorites;
      final snapshot = await fav.listIds();
      await fav.add('B');
      await fav.add('A');
      await fav.add('B');
      expect(snapshot, isEmpty);
      final after = await fav.listIds();
      expect(after, ['B', 'A']);
      try {
        after.add('external');
      } on UnsupportedError {
        /* 只读快照也有效 */
      }
      expect(await fav.listIds(), ['B', 'A']);
      expect(await other.favorites.listIds(), isEmpty);
      expect(
        ApiService.withModules(user: api.user, favorites: fav).favorites,
        same(fav),
      );
      expect((await api.user.fetchProfile()).id, 'mock-user');
      expect(defaultApiEnvironment, ApiEnvironment.mock);
      for (final e in [ApiEnvironment.production, ApiEnvironment.test]) {
        final module = ApiService(environment: e).favorites;
        final unsupported = throwsA(
          anyOf(
            isA<UnimplementedError>(),
            isA<UnsupportedError>(),
            isA<StateError>(),
          ),
        );
        await expectLater(() async => await module.listIds(), unsupported);
        await expectLater(() async => await module.add('xx'), unsupported);
      }
    },
  );
}
