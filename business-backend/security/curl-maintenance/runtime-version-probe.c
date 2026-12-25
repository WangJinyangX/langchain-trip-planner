#include <curl/curl.h>
#include <stdio.h>
#include <string.h>

int main(int argc, char **argv) {
    if (argc != 2 || curl_global_init(CURL_GLOBAL_DEFAULT) != CURLE_OK) {
        return 1;
    }
    const curl_version_info_data *data = curl_version_info(CURLVERSION_NOW);
    if (!data || !data->version || strcmp(data->version, argv[1]) ||
            data->age < CURLVERSION_ELEVENTH || !data->feature_names ||
            !data->protocols || !(data->features & CURL_VERSION_SSL) ||
            !(data->features & CURL_VERSION_HTTP2)) {
        curl_global_cleanup();
        return 1;
    }
    for (const char *const *name = data->feature_names; *name; ++name) {
        printf("feature:%s\n", *name);
    }
    for (const char *const *name = data->protocols; *name; ++name) {
        printf("protocol:%s\n", *name);
    }
    curl_global_cleanup();
    return 0;
}
