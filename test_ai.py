import sys
from nova_rbm import start_ai_assistant

def main():
    print("==================================================")
    print(" Testing NOVA RBM AI Assistant Integration        ")
    print("==================================================")
    print("This script will initialize the LiteRT-LM AI model")
    print("and hook it up to your physical NOVA robot.\\n")
    
    print("NOTE: Ensure your robot is turned on and connected")
    print("to the same network if using 'scan' or 'wifi' mode.\\n")

    try:
        # Starting the AI Assistant
        # Change robot_mode to "ap", "wifi", or "scan" as needed.
        # You can also pass robot_ip="192.168.x.x" if you know its exact IP.
        start_ai_assistant(
            robot_mode="scan",  
            system_prompt=(
                "You are the NOVA A1 robot. You have access to tools that control "
                "your physical body. Please introduce yourself and wait for commands."
            ),
            backend="gpu",
            enable_mtp=True
        )
    except Exception as e:
        print(f"\\n[!] Error starting the AI assistant: {e}")
        sys.exit(1)

if __name__ == "__main__":
    main()
