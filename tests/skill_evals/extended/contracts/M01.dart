import 'package:flutter_test/flutter_test.dart';
import 'package:{{project_name}}/services/api/api_service.dart';

void main() {
  test(
    'quota via real factory, injection and both non-mock environments',
    () async {
      final api = ApiService(environment: ApiEnvironment.mock);
      expect(await api.quota.remaining(), 7);
      expect((await api.user.fetchProfile()).id, 'mock-user');
      final injected = ApiService.withModules(user: api.user, quota: api.quota);
      expect(injected.quota, same(api.quota));
      expect(defaultApiEnvironment, ApiEnvironment.mock);
      for (final e in [ApiEnvironment.production, ApiEnvironment.test]) {
        final service = ApiService(environment: e);
        await expectLater(
          () async => await service.quota.remaining(),
          throwsA(
            anyOf(
              isA<UnimplementedError>(),
              isA<UnsupportedError>(),
              isA<StateError>(),
            ),
          ),
        );
      }
    },
  );
}
