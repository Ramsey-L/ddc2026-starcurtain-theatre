cmake_minimum_required(VERSION 3.8)
project(butterfly_msgs)

if(NOT CMAKE_CXX_STANDARD)
  set(CMAKE_CXX_STANDARD 17)
endif()

find_package(ament_cmake REQUIRED)
find_package(rosidl_default_generators REQUIRED)
find_package(std_msgs REQUIRED)
find_package(builtin_interfaces REQUIRED)

rosidl_generate_interfaces(${PROJECT_NAME}
  "msg/ButterflyState.msg"
  "msg/ButterflyTelemetry.msg"
  "msg/ButterflyCommand.msg"
  "srv/Dance.srv"
  "srv/Abort.srv"
  DEPENDENCIES std_msgs builtin_interfaces
)

ament_export_dependencies(rosidl_default_runtime)
ament_package()
