from setuptools import setup, find_packages

setup(
    name="nova-rbm",
    version="0.3.0",
    packages=find_packages(),
    install_requires=[
        "websocket-client>=1.6.0",
        "requests>=2.28.0",
    ],
    author="robomiracle",
    description="Python SDK to control NOVA A1 Robot — AP & WiFi mode, auto-discovery, live status",
    long_description=open("README.md").read(),
    long_description_content_type="text/markdown",
    url="https://github.com/robomiracle/nova-rbm",
    python_requires=">=3.7",
    keywords=["robot", "nova", "esp32", "websocket", "robotics", "sdk"],
    classifiers=[
        "Programming Language :: Python :: 3",
        "License :: OSI Approved :: MIT License",
        "Operating System :: OS Independent",
        "Topic :: Scientific/Engineering :: Robotics",
    ],
)