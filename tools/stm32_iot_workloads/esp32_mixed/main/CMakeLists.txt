idf_component_register(SRCS "mixed.cpp" "model_tflm.cpp" INCLUDE_DIRS "."
                       REQUIRES esp_timer esp_netif lwip freertos driver
                       EMBED_FILES "har.tflite" "asc.tflite")
target_compile_definitions(${COMPONENT_LIB} PRIVATE F4_WINDOW_REPLAY TF_LITE_STATIC_MEMORY)
if(TINYML_SERIAL_PEER)
    target_compile_definitions(${COMPONENT_LIB} PRIVATE TINYML_SERIAL_PEER=1)
    if(TINYML_SERIAL_SCALE)
        target_compile_definitions(${COMPONENT_LIB} PRIVATE TINYML_SERIAL_SCALE=1)
    endif()
endif()
idf_component_get_property(kernel_lib freertos COMPONENT_LIB)
target_compile_options(${kernel_lib} PRIVATE
                       "$<$<COMPILE_LANGUAGE:C>:-include${CMAKE_CURRENT_SOURCE_DIR}/switch_trace.h>")
# esp-tflite-micro 1.3.3 selects its vendor operators via this compile definition.
if(TINYML_ESP_NN)
    idf_component_get_property(tflm_lib espressif__esp-tflite-micro COMPONENT_LIB)
    target_compile_definitions(${tflm_lib} PRIVATE ESP_NN=1)
endif()
