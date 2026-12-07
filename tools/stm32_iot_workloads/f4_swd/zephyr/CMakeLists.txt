cmake_minimum_required(VERSION 3.20.0)
find_package(Zephyr REQUIRED HINTS $ENV{ZEPHYR_BASE})
project(tinyml_f407_zephyr)

target_compile_definitions(app PRIVATE F4_ZEPHYR F4_WINDOW_REPLAY)
target_include_directories(app PRIVATE .. "${F407_COMMON}" "${INPUTS}")
target_sources(app PRIVATE ../window_jobs.c window_zephyr.c "${TFLM}/model_blobs.S")
target_link_libraries(app PRIVATE "${TFLM_OBJECT}" "${TFLM}/tflm.a" stdc++ m gcc)
