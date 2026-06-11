import os
import subprocess
import tempfile
import atexit

def start_ai_assistant(
    system_prompt="You are NOVA AI, a helpful robot assistant. You have access to tools that control the physical NOVA robot.",
    robot_mode="wifi",
    robot_ip=None,
    model_repo="litert-community/gemma-4-E2B-it-litert-lm",
    model_name="gemma-4-E2B-it.litertlm",
    backend="gpu",
    enable_mtp=True,
):
    """
    Downloads and runs the Gemma 4 E2B model using LiteRT-LM CLI,
    and exposes the robot's functions as tools via a dynamically generated preset.
    
    Parameters
    ----------
    system_prompt : str
        The instructions given to the AI model.
    robot_mode : str
        The connection mode for the robot ("ap", "wifi", or "scan").
    robot_ip : str or None
        Manual IP for the robot.
    model_repo : str
        The huggingface repository to download the model from.
    model_name : str
        The filename of the .litertlm model in the repository.
    backend : str
        The backend to run the model on (e.g. "gpu", "cpu").
    enable_mtp : bool
        Whether to enable multi-token prediction for performance.
    """
    
    preset_code = f'''
import json
from nova_rbm.client import NovaRobot

# Initialize robot connection
print("Connecting to NOVA Robot...")
robot = NovaRobot(mode="{robot_mode}", ip={repr(robot_ip) if robot_ip else 'None'})
try:
    robot.connect()
    print(f"Connected to robot at {{robot.ip}}")
except Exception as e:
    print(f"Warning: Could not connect to robot: {{e}}")

def move_forward() -> str:
    """Drive the robot forward. Used when user asks to go forward."""
    robot.forward()
    return "Moving forward."

def move_backward() -> str:
    """Drive the robot backward. Used when user asks to go back."""
    robot.backward()
    return "Moving backward."

def turn_left() -> str:
    """Spin the robot left. Used when user asks to turn left."""
    robot.left()
    return "Turning left."

def turn_right() -> str:
    """Spin the robot right. Used when user asks to turn right."""
    robot.right()
    return "Turning right."

def stop() -> str:
    """Stop all wheel motors. Used to stop movement."""
    robot.stop()
    return "Stopped moving."

def set_speed(speed: int) -> str:
    """Set motor speed (0-255).
    
    Args:
        speed: Integer between 0 and 255.
    """
    robot.set_speed(speed)
    return f"Speed set to {{speed}}."

def set_servo(servo: int, angle: int) -> str:
    """Move a specific servo (1-5) to the given angle.
    
    Args:
        servo: The servo number (1-5).
        angle: The angle to set the servo to.
    """
    robot.set_servo(servo, angle)
    return f"Servo {{servo}} set to {{angle}} degrees."

def set_color(color: str) -> str:
    """Set LEDs using a colour name.
    
    Args:
        color: The colour name (e.g., 'red', 'green', 'blue', 'white', 'off', 'cyan', 'magenta', 'yellow', 'orange', 'purple', 'pink').
    """
    robot.set_color(color)
    return f"LED colour set to {{color}}."

def get_status() -> str:
    """Get the robot's current status and sensor readings."""
    try:
        return json.dumps(robot.status())
    except Exception as e:
        return f"Error getting status: {{e}}"

system_instruction = {repr(system_prompt)}

tools = [
    move_forward, move_backward, turn_left, turn_right, stop,
    set_speed, set_servo, set_color, get_status
]
'''
    
    # Save preset to a temporary file
    fd, preset_path = tempfile.mkstemp(suffix=".py", prefix="nova_preset_")
    with os.fdopen(fd, 'w') as f:
        f.write(preset_code)
    
    def cleanup():
        try:
            if os.path.exists(preset_path):
                os.remove(preset_path)
        except:
            pass
            
    atexit.register(cleanup)
    
    cmd = [
        "litert-lm", "run",
        f"--from-huggingface-repo={model_repo}",
        model_name,
        f"--backend={backend}",
        f"--preset={preset_path}"
    ]
    
    # Windows needs shell to execute cmd tools sometimes, but powershell litert-lm is usually an exe or bat
    # If enable_mtp is true, append the flag
    if enable_mtp:
        cmd.append("--enable-speculative-decoding=true")
        
    print(f"Starting NOVA AI Assistant...")
    print(f"Running command: {' '.join(cmd)}")
    
    try:
        # Run the litert-lm CLI interactively in the current terminal
        # In Windows shell=True is sometimes needed if litert-lm is a batch script.
        # We will try without shell=True first as it's cleaner.
        subprocess.run(cmd, check=False)
    except FileNotFoundError:
        # Fallback to shell=True for Windows if litert-lm is not directly executable
        try:
            subprocess.run(cmd, check=False, shell=True)
        except Exception as e:
            print(f"Error starting LiteRT-LM: {e}")
            print("Please make sure the litert-lm CLI is installed and in your PATH.")
    except KeyboardInterrupt:
        print("\nExiting NOVA AI Assistant...")
    except Exception as e:
        print(f"Unexpected error: {e}")
    finally:
        cleanup()
